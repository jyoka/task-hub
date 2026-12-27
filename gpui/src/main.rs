//! task-gpui: task-rs's board, rebuilt in GPUI to learn the framework. An experiment: it reads the local files, and
//! writes only through the `task` CLI (the decision view's actions).
//!
//! The GPUI ideas in this file, in the order you meet them:
//!   1. actions! + KeyBinding  - keys are bound to named actions, in a key context ("Board"), not matched in a loop
//!   2. Board (an Entity)      - the one piece of state; GPUI owns it, we hold handles
//!   3. cx.spawn + background  - a watcher reads the files on a thread pool and pushes the result to the UI thread
//!   4. cx.notify()            - "my state changed": GPUI calls render() again on the next frame
//!   5. render()               - rebuilds the whole element tree from state, every time (cheap: elements are throwaway)
//!   6. uniform_list           - virtualized: only the visible rows are built, so a 50k-line log costs the same as 50
//!   7. flexbox styling        - Tailwind-like methods, laid out by Taffy; the narrow layout is one `.when(narrow, ..)`
//!   8. on-demand async        - the card view reads comments when it opens: the cached copy first, then GitHub,
//!                               both on the background executor; the Task is held by the view, so leaving cancels it.
//!                               The PR's size (`gh pr view`, Board::read_diff) is read beside them the same way
//!   9. a text input + IME     - the comment box (src/comment_box.rs) is its own Entity with its own focus and key
//!                               context; the board's keys are bound in "Board && !CommentBox", so they type into it
//!  10. a subprocess per action - Approve / Approve (Ready) / Send back / Note run the `task` CLI on the background executor
//!                               (src/actions.rs); the view shows what it printed, then reloads. When it worked,
//!                               the view moves on to the next card to decide (data::next_to_decide)

mod actions;
mod comment_box;
mod data;
mod markdown;
mod one_line;
mod report;

use actions::Action;
use comment_box::CommentBox;
use data::{decides, opens_decision, Snapshot, NEEDS_USER, STATUSES};
use one_line::one_line;
use gpui::{
    actions, div, prelude::*, px, relative, rgb, rgba, uniform_list, App, Application, Bounds, Context, Entity,
    DefiniteLength, FocusHandle, KeyBinding, Pixels, Rgba, ScrollStrategy, SharedString, Task, TitlebarOptions, UniformListScrollHandle,
    ScrollHandle, Window, WindowBounds, WindowOptions, size,
};
use std::collections::BTreeSet;
use std::rc::Rc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

// ---------- 1. actions: what the user can do, independent of which key does it ----------

actions!(task_gpui, [SelectNext, SelectPrev, PageDown, PageUp, Top, Bottom, OpenIssue, OpenLog, OpenBrowser, Back, Reload, Quit, CloseWindow,
    ToggleIssue, NextItem, PrevItem, ToggleTick, FoldDetails, FoldRoute, FoldComments, FilterOrFiles,
    EditComment, LeaveBox, Approve, SendBack, Note, Confirm]);

const CONTEXT: &str = "Board";
/// The board's keys apply only while the comment box does not have focus: inside it, j or q is a letter.
const BOARD_KEYS: &str = "Board && !CommentBox";

fn keymap() -> Vec<KeyBinding> {
    let c = Some(BOARD_KEYS);
    let mut keys = vec![
        KeyBinding::new("j", SelectNext, c),
        KeyBinding::new("down", SelectNext, c),
        KeyBinding::new("k", SelectPrev, c),
        KeyBinding::new("up", SelectPrev, c),
        KeyBinding::new("space", PageDown, c),
        KeyBinding::new("pagedown", PageDown, c),
        KeyBinding::new("pageup", PageUp, c),
        KeyBinding::new("g", Top, c),
        KeyBinding::new("shift-g", Bottom, c),
        KeyBinding::new("enter", OpenIssue, c),
        KeyBinding::new("l", OpenLog, c),
        KeyBinding::new("b", OpenBrowser, c),
        KeyBinding::new("escape", Back, c),
        KeyBinding::new("r", Reload, c),
        KeyBinding::new("i", ToggleIssue, c),
        KeyBinding::new("n", NextItem, c),
        KeyBinding::new("shift-n", PrevItem, c),
        KeyBinding::new("x", ToggleTick, c),
        KeyBinding::new("d", FoldDetails, c),
        KeyBinding::new("shift-l", FoldRoute, c),
        KeyBinding::new("c", FoldComments, c),
        KeyBinding::new("f", FilterOrFiles, c), // the board: only the selected card's events; the decision view: its files
        KeyBinding::new("q", Quit, c),
        // the decision view's actions; Approve, Approve (Ready) and Send back ask first (y or Enter). a is the
        // approval the card asks for: Approve (Ready) on a Backlog card, Approve on the rest
        KeyBinding::new("e", EditComment, c),
        KeyBinding::new("a", Approve, c),
        KeyBinding::new("s", SendBack, c),
        KeyBinding::new("m", Note, c),
        KeyBinding::new("y", Confirm, c),
        // anywhere, the comment box included. secondary is cmd on macOS and ctrl elsewhere; ctrl-q stays on every system
        KeyBinding::new("ctrl-q", Quit, None),
        KeyBinding::new("secondary-q", Quit, None),
        KeyBinding::new("secondary-w", CloseWindow, None),
        KeyBinding::new("escape", LeaveBox, Some(comment_box::CONTEXT)),
    ];
    keys.extend(comment_box::keymap());
    keys
}

// ---------- colors (dark, Catppuccin-ish) ----------

const BG: u32 = 0x1e1e2e;
const PANEL: u32 = 0x181825;
const LINE: u32 = 0x313244;
const TEXT: u32 = 0xcdd6f4;
const MUTED: u32 = 0x7f849c;
const ACCENT: u32 = 0x89b4fa;
const GREEN: u32 = 0xa6e3a1;
const RED: u32 = 0xf38ba8;

/// One card's row in the list.
const ROW: f32 = 32.;

/// The list's height in the narrow layout, where the details are under it: (its rows, the most it may take of the
/// area it shares with the details). The layout takes the smaller one, so a few cards leave no empty space and many
/// scroll. No cards: one row, for "no open tasks". The 1px is the pane's bottom border, which its height includes.
fn list_height(cards: usize) -> (Pixels, DefiniteLength) {
    (px(cards.max(1) as f32 * ROW + 1.), relative(0.45))
}

fn status_color(status: &str) -> u32 {
    match status {
        "Backlog" => 0xf9e2af,
        "Ready" => 0x94e2d5,
        "In progress" => 0x89b4fa,
        "In review" => 0xcba6f7,
        "wait for merge" => 0xfab387,
        "Blocked" => 0xf38ba8,
        "Done" | "merged" => 0xa6e3a1,
        _ => MUTED,
    }
}

/// The same hue at 20% for a badge's background.
fn tint(color: u32) -> Rgba {
    rgba((color << 8) | 0x33)
}

fn badge(label: impl Into<SharedString>, color: u32) -> impl IntoElement {
    div().px_2().rounded_md().bg(tint(color)).text_color(rgb(color)).text_xs().whitespace_nowrap().child(label.into())
}

/// A tooltip: one short line. gpui wants a view for it, so it is an Entity of its own.
struct Tip(SharedString);

impl Render for Tip {
    fn render(&mut self, _: &mut Window, _: &mut Context<Self>) -> impl IntoElement {
        div().px_2().py_1().rounded_md().bg(rgb(LINE)).text_color(rgb(TEXT)).text_xs().child(self.0.clone())
    }
}

// ---------- 2. the state: one Entity ----------

enum Mode {
    Board,
    /// One task's Issue or log over the whole window. `lines` is shared, not copied, on each render.
    Reader { title: SharedString, lines: Rc<Vec<SharedString>>, top: usize },
    /// One task's Issue, rendered as markdown. Variable-height blocks, so a plain scrolling div, not a uniform_list.
    /// `from_decision`: opened from the decision view, so Esc and i go back there, not to the board.
    Doc { title: SharedString, url: String, doc: Arc<Vec<markdown::Block>>, from_decision: bool },
    /// An In review, Blocked or wait for merge card's result, to decide from, or a Backlog card's Goal, to approve.
    /// Any other card (Ready, In progress, Done) opens it too, for a Note only: its Goal and comments, the box and
    /// Note (`Decision::note_only`). Its state is `Board::decision`.
    Decision,
}

type Md = Arc<Vec<markdown::Block>>;

/// The decision view's reading column, in pixels.
const COLUMN: f32 = 820.;

/// The latest report, split and parsed to markdown on the background executor: render() only builds elements.
struct Parsed {
    /// The report comment's time: with the task, the key of its ticks.
    at: String,
    report: report::Report,
    blocked: Md,
    summary: Md,
    how_to_check: Md,
    details: Md,
    automated_review: Md,
    learning_route: Md,
    review: Vec<(String, Md)>,
}

/// What one read of the comments (cached or fresh) gives the view.
struct Loaded {
    comments: report::Comments,
    report: Option<Parsed>,
    /// Every comment's body as markdown, oldest first.
    docs: Vec<Md>,
    /// The ticks saved for this report.
    checked: BTreeSet<String>,
}

/// Runs on the background executor: parse everything once.
fn prepare(comments: report::Comments, task_key: &str) -> Loaded {
    let md = |s: &str| Arc::new(markdown::parse(s));
    let report = comments.latest_report().map(|c| {
        let r = report::parse(&c.body);
        Parsed {
            at: c.created_at.clone(),
            blocked: md(&r.blocked),
            summary: md(&r.summary),
            how_to_check: md(&r.how_to_check),
            details: md(&r.details),
            automated_review: md(&r.automated_review),
            learning_route: md(&r.learning_route),
            review: r.review.iter().map(|i| (i.clone(), md(i))).collect(),
            report: r,
        }
    });
    let checked = report.as_ref().map(|p| report::load_checks(&report::checks_path(), task_key, &p.at)).unwrap_or_default();
    let docs = comments.list.iter().map(|c| md(&c.body)).collect();
    Loaded { comments, report, docs, checked }
}

/// The decision view's state. Dropping it (leaving the view) drops `_load`, which cancels a read still going.
struct Decision {
    task: data::Task,
    /// `owner/repo#num`: the ticks' key.
    key: String,
    loaded: Option<Loaded>,
    checked: BTreeSet<String>,
    /// Where the comments came from: "reading GitHub…", "updated", an error. Shown small in the header.
    note: String,
    /// Folded sections: Details, Learning route, Comments, the PR's changed files.
    open: [bool; 4],
    /// The Please review item that n / shift-n / x act on.
    cursor: usize,
    scroll: ScrollHandle,
    /// The index of the first Please review item among the scroll column's children (set by render), for scrolling
    /// to the cursor.
    first_item: usize,
    /// Approve, Approve (Ready) or Send back waiting for y / Enter (Esc cancels).
    confirm: Option<Action>,
    /// The action whose `task` command is running now (one at a time).
    running: Option<Action>,
    /// The last action's result: what `task` printed, or its error.
    outcome: Option<(Action, Outcome)>,
    _load: Task<()>,
    /// The PR's changed files and line counts (`Board::read_diff`), and the PR they are for.
    diff: Diff,
    diff_pr: String,
    /// The `gh pr view` still going; dropped with the view, which cancels it.
    _diff: Option<Task<()>>,
}

/// The PR's size in the decision view: read with `gh pr view` (read only) when the view opens.
enum Diff {
    /// The card has no PR (yet): nothing is shown.
    NoPr,
    Reading,
    Read(report::PrDiff),
    /// gh failed: its last error line, shown in one short line; the rest of the view goes on.
    Failed(String),
}

impl Decision {
    /// Takes a read in. The ticks made since the view opened stay when it is the same report; a newer report starts
    /// with its own saved ticks (none, the first time).
    fn set_loaded(&mut self, l: Loaded) {
        let same_report = self.loaded.as_ref().and_then(|o| o.report.as_ref()).map(|p| &p.at)
            == l.report.as_ref().map(|p| &p.at);
        if !same_report || self.loaded.is_none() {
            self.checked = l.checked.clone();
        }
        self.loaded = Some(l);
        self.cursor = self.cursor.min(self.items().saturating_sub(1));
    }

    /// A card that is not one to decide or approve (Ready, In progress, Done): the view is for a Note only. Its
    /// Goal and comments show; an older run's report is only one of the comments, not a checklist to decide from.
    fn note_only(&self) -> bool {
        !opens_decision(&self.task.status)
    }

    fn parsed(&self) -> Option<&Parsed> {
        self.loaded.as_ref().and_then(|l| l.report.as_ref()).filter(|_| !self.note_only())
    }

    fn items(&self) -> usize {
        self.parsed().map_or(0, |p| p.review.len())
    }

    /// The report's PR line, else the run's PR.
    fn pr(&self) -> String {
        self.parsed().map(|p| p.report.pr.clone()).filter(|p| !p.is_empty()).unwrap_or_else(|| self.task.pr.clone())
    }
}

/// What the last action came to, shown under the actions.
enum Outcome {
    /// `task` succeeded: what it printed.
    Done(String),
    /// `task` failed: what it printed (its `error:` and `help:` lines), or why it could not run.
    Failed(String),
    /// Never started: it does not apply to the card, or the box is empty.
    NotRun(String),
}

/// Tick saves run on the background executor and could finish out of order; each carries a number, and an older
/// one never overwrites a newer one.
static SAVES: AtomicU64 = AtomicU64::new(0);
static SAVED: Mutex<u64> = Mutex::new(0);

/// The flash lines shown so far: each timer clears only its own.
static FLASHES: AtomicU64 = AtomicU64::new(0);
/// How long the last card's result stays over the next one.
const FLASH: Duration = Duration::from_secs(8);

/// The comment box's grey text on a card to decide or approve, and on any other card (Note only).
const BOX_HINT: &str = "Write a comment: Send back (s) runs the card again with it, Note (m) only records it. Enter: new line · Esc: leave the box";
const BOX_HINT_NOTE: &str = "Write a note for the Issue: Note (m) records it, nothing else changes. Enter: new line · Esc: leave the box";

/// A card's `owner/repo#num`: the decision view's key, the same across reloads.
fn card_key(t: &data::Task) -> String {
    format!("{}#{}", t.issues, t.num)
}

struct Board {
    snap: Snapshot,
    selected: usize,
    /// EVENTS lists only the selected card's events (f).
    filter_events: bool,
    mode: Mode,
    focus: FocusHandle,
    list_scroll: UniformListScrollHandle,
    reader_scroll: UniformListScrollHandle,
    doc_scroll: ScrollHandle,
    decision: Option<Decision>,
    /// The comment box, one for the app. `draft_for`: the card (`owner/repo#num`) its text was written for; opening
    /// another card's decision view empties it.
    comment: Entity<CommentBox>,
    draft_for: String,
    /// The last card's green result, one line over the next card's decision view (or the board) for a few seconds
    /// after the view moved on. The number tells a newer one from the one a timer is about to clear.
    flash: Option<(u64, SharedString)>,
    reloads: u64,
    /// Held so it lives as long as the Board: dropping a gpui Task cancels it.
    _watcher: Task<()>,
}

impl Board {
    fn new(cx: &mut Context<Self>) -> Self {
        Board {
            snap: data::load(), // the first frame shows data, not a spinner
            selected: 0,
            filter_events: false,
            mode: Mode::Board,
            focus: cx.focus_handle(),
            list_scroll: UniformListScrollHandle::new(),
            reader_scroll: UniformListScrollHandle::new(),
            doc_scroll: ScrollHandle::new(),
            decision: None,
            comment: cx.new(|cx| CommentBox::new(BOX_HINT, cx)),
            draft_for: String::new(),
            flash: None,
            reloads: 1,
            _watcher: Self::watch(cx),
        }
    }

    // ---------- 3. async: the file watcher ----------

    /// Every second, fingerprint the files on the background thread pool; when they changed, load them there too,
    /// then hop back to the UI thread to swap the snapshot in. The UI thread never touches the disk.
    fn watch(cx: &mut Context<Self>) -> Task<()> {
        cx.spawn(async move |this, cx| {
            let mut last = data::signature();
            loop {
                cx.background_executor().timer(Duration::from_millis(std::env::var("TASK_GPUI_TICK_MS").ok().and_then(|s| s.parse().ok()).unwrap_or(1000))).await;
                let (sig, snap) = cx.background_executor().spawn(async move {
                    let sig = data::signature();
                    let snap = (sig != last).then(data::load);
                    (sig, snap)
                }).await;
                last = sig;
                // update() fails once the window (and so the Board) is gone: then the loop ends
                let alive = this.update(cx, |board, cx| {
                    if let Some(snap) = snap {
                        board.apply(snap);
                    }
                    cx.notify(); // 4. re-render: also keeps the "N ago" label fresh
                });
                if alive.is_err() {
                    break;
                }
            }
        })
    }

    /// Take a new snapshot, keeping the selection on the same task when it is still there.
    fn apply(&mut self, snap: Snapshot) {
        let id = self.task().map(|t| t.id.clone());
        self.snap = snap;
        self.reloads += 1;
        self.selected = id.and_then(|id| self.snap.tasks.iter().position(|t| t.id == id)).unwrap_or(0)
            .min(self.snap.tasks.len().saturating_sub(1));
    }

    fn task(&self) -> Option<&data::Task> {
        self.snap.tasks.get(self.selected)
    }

    /// How many cards wait for a decision, the card `key` left out (the decision view's "N more to decide").
    fn left_to_decide(&self, key: &str) -> usize {
        self.snap.tasks.iter().filter(|t| decides(&t.status) && card_key(t) != key).count()
    }

    /// Where the view goes after an action on the card `key` (`data::after_action`): the next card down `order`
    /// (the board as it was shown, keys top to bottom) that waits for a decision in the current snapshot. An
    /// `After::Open` here holds the card's index in the snapshot.
    fn after_action(&self, worked: bool, decided: bool, order: &[String], key: &str) -> data::After {
        let at = |k: &str| self.snap.tasks.iter().position(|t| card_key(t) == k);
        // cards that came onto the board since: after the ones that were shown
        let mut order = order.to_vec();
        order.extend(self.snap.tasks.iter().map(card_key).filter(|k| !order.contains(k)).collect::<Vec<_>>());
        let needs: Vec<bool> = order.iter().map(|k| at(k).is_some_and(|ix| decides(&self.snap.tasks[ix].status))).collect();
        let current = order.iter().position(|k| k == key);
        match data::after_action(worked, decided, &needs, current) {
            data::After::Open(i) => at(&order[i]).map_or(data::After::Board, data::After::Open),
            other => other,
        }
    }

    /// Shows the line over the view for a few seconds.
    fn show_flash(&mut self, line: String, cx: &mut Context<Self>) {
        let n = FLASHES.fetch_add(1, Ordering::SeqCst);
        self.flash = Some((n, line.into()));
        cx.spawn(async move |this, cx| {
            cx.background_executor().timer(FLASH).await;
            let _ = this.update(cx, |board, cx| {
                if board.flash.as_ref().is_some_and(|(m, _)| *m == n) {
                    board.flash = None;
                    cx.notify();
                }
            });
        }).detach();
    }

    // ---------- action handlers: plain methods, wired up in render() with cx.listener ----------

    fn move_by(&mut self, delta: isize, cx: &mut Context<Self>) {
        match &mut self.mode {
            Mode::Board => {
                let n = self.snap.tasks.len();
                if n == 0 {
                    return;
                }
                self.selected = (self.selected as isize + delta).clamp(0, n as isize - 1) as usize;
                self.list_scroll.scroll_to_item(self.selected, ScrollStrategy::Center);
            }
            Mode::Reader { lines, top, .. } => {
                *top = (*top as isize + delta).clamp(0, lines.len().saturating_sub(1) as isize) as usize;
                self.reader_scroll.scroll_to_item_strict(*top, ScrollStrategy::Top);
            }
            Mode::Doc { .. } => Self::scroll_by(&self.doc_scroll, delta),
            Mode::Decision => {
                if let Some(d) = &self.decision {
                    Self::scroll_by(&d.scroll, delta);
                }
            }
        }
        cx.notify();
    }

    fn scroll_by(scroll: &ScrollHandle, delta: isize) {
        // pixels, not lines: one step is 40px, a page (30 steps) is capped to about one screen; g / G (Top, Bottom)
        // go all the way
        let max = scroll.max_offset().height;
        let mut at = scroll.offset();
        at.y = match delta {
            1_000_000.. => -max, // GPUI scroll offsets go negative
            ..=-1_000_000 => px(0.),
            _ => {
                let step = if delta.abs() >= 30 { delta.signum() as f32 * 600. } else { delta as f32 * 40. };
                (at.y - px(step)).clamp(-max, px(0.))
            }
        };
        scroll.set_offset(at);
    }

    fn select_next(&mut self, _: &SelectNext, _: &mut Window, cx: &mut Context<Self>) { self.move_by(1, cx) }
    fn select_prev(&mut self, _: &SelectPrev, _: &mut Window, cx: &mut Context<Self>) { self.move_by(-1, cx) }
    fn page_down(&mut self, _: &PageDown, _: &mut Window, cx: &mut Context<Self>) { self.move_by(30, cx) }
    fn page_up(&mut self, _: &PageUp, _: &mut Window, cx: &mut Context<Self>) { self.move_by(-30, cx) }
    fn top(&mut self, _: &Top, _: &mut Window, cx: &mut Context<Self>) { self.move_by(-1_000_000, cx) }
    fn bottom(&mut self, _: &Bottom, _: &mut Window, cx: &mut Context<Self>) { self.move_by(1_000_000, cx) }

    fn open_reader(&mut self, title: String, lines: Vec<String>, cx: &mut Context<Self>) {
        let lines = Rc::new(lines.into_iter().map(SharedString::from).collect());
        self.mode = Mode::Reader { title: title.into(), lines, top: 0 };
        self.reader_scroll = UniformListScrollHandle::new();
        cx.notify();
    }

    /// Enter: an In review, Blocked, wait for merge or Backlog card opens the decision view; any other card the same
    /// view for a Note only (its Goal, its comments, the box and Note).
    fn open_issue(&mut self, _: &OpenIssue, window: &mut Window, cx: &mut Context<Self>) {
        if matches!(self.mode, Mode::Decision) {
            self.confirm(&Confirm, window, cx); // Enter answers a confirmation
            return;
        }
        if !matches!(self.mode, Mode::Board) {
            return;
        }
        let Some(t) = self.task().cloned() else { return };
        self.open_decision(t, cx);
    }

    /// TASK_GPUI_OPEN=<card number>: start with that card selected and opened as Enter would (for trying a view).
    fn open_at_start(&mut self, cx: &mut Context<Self>) {
        let Some(id) = std::env::var("TASK_GPUI_OPEN").ok().filter(|s| !s.is_empty()) else { return };
        if let Some(ix) = self.snap.tasks.iter().position(|t| t.id == id) {
            self.selected = ix;
            let t = self.snap.tasks[ix].clone();
            self.open_decision(t, cx);
        }
    }

    fn show_issue(&mut self, t: &data::Task, from_decision: bool, cx: &mut Context<Self>) {
        self.mode = Mode::Doc { title: format!("#{} {}", t.id, t.title).into(), url: t.url.clone(), doc: t.doc.clone(),
                                from_decision };
        self.doc_scroll = ScrollHandle::new();
        cx.notify();
    }

    /// i: the Issue (the Goal) from the decision view, and back; on the board, the selected card's Issue.
    fn toggle_issue(&mut self, _: &ToggleIssue, _: &mut Window, cx: &mut Context<Self>) {
        match &self.mode {
            Mode::Decision => {
                if let Some(t) = self.decision.as_ref().map(|d| d.task.clone()) {
                    self.show_issue(&t, true, cx);
                }
            }
            Mode::Doc { from_decision: true, .. } => {
                self.mode = Mode::Decision;
                cx.notify();
            }
            Mode::Board => {
                if let Some(t) = self.task().cloned() {
                    self.show_issue(&t, false, cx);
                }
            }
            _ => {}
        }
    }

    // ---------- 8. the decision view: comments on demand ----------

    /// Opens the view at once (the card's own fields), then reads the comments on the background executor: the
    /// cached copy first, then GitHub. The board itself never reads the network; only this does, when asked.
    /// A card that is not one to decide opens with its comments unfolded: they are what there is to read, and a
    /// Note shows there after it is posted.
    fn open_decision(&mut self, t: data::Task, cx: &mut Context<Self>) {
        let key = card_key(&t);
        let note_only = !opens_decision(&t.status);
        let (issues, num, task_key) = (t.issues.clone(), t.num, key.clone());
        let load = cx.spawn(async move |this, cx| {
            let k = task_key.clone();
            let (i, n) = (issues.clone(), num);
            let cached = cx.background_executor()
                .spawn(async move { report::saved_comments(&i, n).map(|c| prepare(c, &k)) }).await;
            let had_cache = cached.is_some();
            let _ = this.update(cx, |board, cx| {
                if let Some(d) = board.decision.as_mut().filter(|d| d.key == task_key) {
                    d.note = match &cached {
                        Some(l) => format!("local copy from {} ago · reading GitHub…", data::ago(data::now() - l.comments.fetched_at)),
                        None => "reading the comments from GitHub…".into(),
                    };
                    if let Some(l) = cached {
                        d.set_loaded(l);
                    }
                    board.read_diff(cx); // the report's PR line may name the PR
                    cx.notify();
                }
            });
            let k = task_key.clone();
            let fresh = cx.background_executor()
                .spawn(async move { report::fetch_comments(&issues, num).map(|c| prepare(c, &k)) }).await;
            let _ = this.update(cx, |board, cx| {
                let Some(d) = board.decision.as_mut().filter(|d| d.key == task_key) else { return };
                match fresh {
                    Ok(l) => {
                        let same = d.loaded.as_ref().map_or(false, |old| old.comments.list == l.comments.list);
                        d.note = if !had_cache { "read from GitHub just now".into() }
                            else if same { "up to date with GitHub".into() }
                            else { "updated: newer comments from GitHub".into() };
                        d.set_loaded(l);
                        board.read_diff(cx);
                    }
                    Err(e) => {
                        d.note = if had_cache { format!("could not read GitHub ({e}); showing the local copy") }
                            else { format!("could not read GitHub: {e}") };
                    }
                }
                cx.notify();
            });
        });
        if self.draft_for != key {
            self.comment.update(cx, |b, cx| b.clear(cx));
            self.draft_for = key.clone();
        }
        self.comment.update(cx, |b, cx| b.set_placeholder(if note_only { BOX_HINT_NOTE } else { BOX_HINT }, cx));
        self.decision = Some(Decision {
            task: t, key, loaded: None, checked: BTreeSet::new(), note: "reading the local copy…".into(),
            open: [false, false, note_only, false], cursor: 0, scroll: ScrollHandle::new(), first_item: 0, confirm: None,
            running: None, outcome: None, _load: load, diff: Diff::NoPr, diff_pr: String::new(), _diff: None,
        });
        self.mode = Mode::Decision;
        self.read_diff(cx);
        cx.notify();
    }

    /// Reads the PR's changed files and line counts on the background executor (`gh pr view`, read only; TASK_GH
    /// replaces gh), once per PR: when the view opens with the card's PR, and again when the report, read with the
    /// comments, names a PR the card did not have. No PR, nothing to read and nothing shown.
    fn read_diff(&mut self, cx: &mut Context<Self>) {
        let Some(d) = self.decision.as_mut() else { return };
        let pr = d.pr();
        if pr == d.diff_pr {
            return;
        }
        d.diff_pr = pr.clone();
        if pr.is_empty() {
            (d.diff, d._diff) = (Diff::NoPr, None);
            return;
        }
        d.diff = Diff::Reading;
        let key = d.key.clone();
        d._diff = Some(cx.spawn(async move |this, cx| {
            let p = pr.clone();
            let read = cx.background_executor().spawn(async move { report::fetch_pr_diff(&p) }).await;
            let _ = this.update(cx, |board, cx| {
                if let Some(d) = board.decision.as_mut().filter(|d| d.key == key && d.diff_pr == pr) {
                    d.diff = match read { Ok(x) => Diff::Read(x), Err(e) => Diff::Failed(e) };
                    cx.notify();
                }
            });
        }));
    }

    fn next_item(&mut self, _: &NextItem, _: &mut Window, cx: &mut Context<Self>) { self.move_cursor(1, cx) }
    fn prev_item(&mut self, _: &PrevItem, _: &mut Window, cx: &mut Context<Self>) { self.move_cursor(-1, cx) }

    fn move_cursor(&mut self, delta: isize, cx: &mut Context<Self>) {
        let Some(d) = self.decision.as_mut().filter(|_| matches!(self.mode, Mode::Decision)) else { return };
        let n = d.items();
        if n == 0 {
            return;
        }
        d.cursor = (d.cursor as isize + delta).clamp(0, n as isize - 1) as usize;
        d.scroll.scroll_to_item(d.first_item + d.cursor);
        cx.notify();
    }

    fn toggle_tick(&mut self, _: &ToggleTick, _: &mut Window, cx: &mut Context<Self>) {
        if let Some(ix) = self.decision.as_ref().filter(|_| matches!(self.mode, Mode::Decision)).map(|d| d.cursor) {
            self.tick(ix, cx);
        }
    }

    /// Ticks or unticks a Please review item and saves the ticks on the background executor. Local only.
    fn tick(&mut self, ix: usize, cx: &mut Context<Self>) {
        let Some(d) = self.decision.as_mut() else { return };
        let Some((key, at, item)) = d.loaded.as_ref().and_then(|l| l.report.as_ref())
            .and_then(|p| p.review.get(ix).map(|(item, _)| (d.key.clone(), p.at.clone(), item.clone()))) else { return };
        if !d.checked.remove(&item) {
            d.checked.insert(item);
        }
        d.cursor = ix;
        let checked = d.checked.clone();
        let n = SAVES.fetch_add(1, Ordering::SeqCst) + 1;
        cx.background_executor().spawn(async move {
            let mut saved = SAVED.lock().unwrap_or_else(|e| e.into_inner());
            if n > *saved {
                if let Err(e) = report::save_checks(&report::checks_path(), &key, &at, &checked) {
                    eprintln!("task-gpui: could not save the ticks: {e}");
                }
                *saved = n;
            }
        }).detach();
        cx.notify();
    }

    fn fold(&mut self, which: usize, cx: &mut Context<Self>) {
        if let Some(d) = self.decision.as_mut().filter(|_| matches!(self.mode, Mode::Decision)) {
            d.open[which] = !d.open[which];
            cx.notify();
        }
    }

    fn fold_details(&mut self, _: &FoldDetails, _: &mut Window, cx: &mut Context<Self>) { self.fold(0, cx) }
    fn fold_route(&mut self, _: &FoldRoute, _: &mut Window, cx: &mut Context<Self>) { self.fold(1, cx) }
    fn fold_comments(&mut self, _: &FoldComments, _: &mut Window, cx: &mut Context<Self>) { self.fold(2, cx) }

    /// f on the board: EVENTS lists only the selected card's events, or all of them again. In the decision view: the
    /// PR's changed files.
    fn filter_or_files(&mut self, _: &FilterOrFiles, _: &mut Window, cx: &mut Context<Self>) {
        if matches!(self.mode, Mode::Board) {
            self.filter_events = !self.filter_events;
            cx.notify();
        } else {
            self.fold(3, cx);
        }
    }

    /// The card whose events alone are listed: the selected one, so the filter follows the selection. None: all.
    fn events_of(&self) -> Option<&str> {
        self.task().filter(|_| self.filter_events).map(|t| t.id.as_str())
    }

    fn open_log(&mut self, _: &OpenLog, _: &mut Window, cx: &mut Context<Self>) {
        let Some(t) = self.task().cloned() else { return };
        let lines = if t.log.is_empty() { vec!["no run log for this task yet".into()] } else { data::file_lines(&t.log) };
        self.open_reader(format!("#{} log · {} lines", t.id, lines.len()), lines, cx);
    }

    fn open_browser(&mut self, _: &OpenBrowser, _: &mut Window, cx: &mut Context<Self>) {
        let in_decision = matches!(self.mode, Mode::Decision | Mode::Doc { from_decision: true, .. });
        if let Some(d) = self.decision.as_ref().filter(|_| in_decision) {
            let pr = d.pr();
            cx.open_url(if pr.is_empty() { &d.task.url } else { &pr });
        } else if let Some(t) = self.task() {
            let url = if t.pr.is_empty() { t.url.clone() } else { t.pr.clone() };
            cx.open_url(&url);
        }
    }

    fn back(&mut self, _: &Back, _: &mut Window, cx: &mut Context<Self>) {
        if let Some(d) = self.decision.as_mut().filter(|d| d.confirm.is_some() && matches!(self.mode, Mode::Decision)) {
            d.confirm = None; // Esc answers "no"
            cx.notify();
            return;
        }
        if matches!(self.mode, Mode::Doc { from_decision: true, .. }) {
            self.mode = Mode::Decision;
        } else {
            self.mode = Mode::Board;
            self.decision = None; // cancels a read still going
        }
        cx.notify();
    }

    fn reload(&mut self, _: &Reload, _: &mut Window, cx: &mut Context<Self>) {
        if matches!(self.mode, Mode::Decision) {
            self.reread(cx); // r in the decision view: read the comments again
            return;
        }
        self.apply(data::load());
        cx.notify();
    }

    /// Reads the decision view's comments again, keeping the folds, the cursor, the ticks and the last outcome.
    fn reread(&mut self, cx: &mut Context<Self>) {
        if let Some(old) = self.decision.take() {
            self.open_decision(old.task.clone(), cx);
            if let Some(d) = self.decision.as_mut() {
                (d.open, d.cursor) = (old.open, old.cursor);
                d.checked = old.checked;
                d.loaded = old.loaded;
                (d.confirm, d.running, d.outcome) = (old.confirm, old.running, old.outcome);
            }
            self.read_diff(cx); // the report kept above may name the PR the card does not have
            // the PR's last read shows until the new one comes back
            if let Some(d) = self.decision.as_mut().filter(|d| d.diff_pr == old.diff_pr) {
                if matches!(old.diff, Diff::Read(_)) {
                    d.diff = old.diff;
                }
            }
        }
    }

    // ---------- 10. the actions: the `task` CLI on the background executor ----------

    /// e: into the comment box.
    fn edit_comment(&mut self, _: &EditComment, window: &mut Window, cx: &mut Context<Self>) {
        if matches!(self.mode, Mode::Decision) {
            window.focus(&self.comment.read(cx).focus_handle);
            cx.notify();
        }
    }

    /// Esc in the comment box: back to the board's keys (the text stays).
    fn leave_box(&mut self, _: &LeaveBox, window: &mut Window, cx: &mut Context<Self>) {
        window.focus(&self.focus);
        cx.notify();
    }

    /// a: the approval the card asks for (Approve (Ready) on a Backlog card, Approve on the rest).
    fn approve(&mut self, _: &Approve, w: &mut Window, cx: &mut Context<Self>) {
        let Some(status) = self.decision.as_ref().map(|d| d.task.status.clone()) else { return };
        self.request(Action::approval(&status), w, cx)
    }
    fn send_back(&mut self, _: &SendBack, w: &mut Window, cx: &mut Context<Self>) { self.request(Action::SendBack, w, cx) }
    fn note(&mut self, _: &Note, w: &mut Window, cx: &mut Context<Self>) { self.request(Action::Note, w, cx) }

    /// A key or a button asked for an action: check it applies and has its text, then ask (Approve, Approve (Ready),
    /// Send back) or run it (Note).
    fn request(&mut self, action: Action, window: &mut Window, cx: &mut Context<Self>) {
        let text = self.comment.read(cx).text().to_string();
        let Some(d) = self.decision.as_mut().filter(|_| matches!(self.mode, Mode::Decision)) else { return };
        if d.running.is_some() {
            return;
        }
        d.confirm = None;
        if !action.applies(&d.task.status, !d.pr().is_empty()) {
            let why = if action == Action::Approve && d.pr().is_empty() { "the card has no PR to merge".to_string() }
                else { format!("it does not apply to a card in {}", d.task.status) };
            d.outcome = Some((action, Outcome::NotRun(why)));
        } else if let Err(e) = actions::text_for(action, &text) {
            d.outcome = Some((action, Outcome::NotRun(e)));
        } else if action.confirms() {
            d.confirm = Some(action);
            window.focus(&self.focus); // so y / Enter / Esc answer, even from a click while typing
        } else {
            self.start_action(action, text, cx);
            return;
        }
        cx.notify();
    }

    /// y or Enter (or the Yes button): run the action that was asked about.
    fn confirm(&mut self, _: &Confirm, _: &mut Window, cx: &mut Context<Self>) {
        let Some(action) = self.decision.as_mut().filter(|_| matches!(self.mode, Mode::Decision))
            .and_then(|d| d.confirm.take()) else { return };
        let text = self.comment.read(cx).text().to_string();
        self.start_action(action, text, cx);
        cx.notify();
    }

    /// Runs `task <action> <id>` on the background executor (never the UI thread), then loads the board files
    /// again. When it worked and the view is still on the card, the view moves on to the next card to decide
    /// (`decide_next`); when it failed, or it was a Note on a card not to decide (`Decision::note_only`), it stays
    /// and reads the comments again, so what `task` printed and the posted note show. Detached, not
    /// held by the view: a command that started finishes even if you leave the view; its result is then shown only
    /// if you are back on that card.
    fn start_action(&mut self, action: Action, text: String, cx: &mut Context<Self>) {
        let Some(d) = self.decision.as_mut() else { return };
        let Ok(text) = actions::text_for(action, &text) else { return };
        let (id, key) = (d.task.id.clone(), d.key.clone());
        let decided = !d.note_only(); // as the card was when the action started
        let card = id.clone();
        d.running = Some(action);
        d.outcome = None;
        let program = actions::program();
        cx.spawn(async move |this, cx| {
            let (result, snap) = cx.background_executor().spawn(async move {
                let r = actions::run(&program, action, &id, &text, actions::DEADLINE);
                (r, data::load())
            }).await;
            let _ = this.update(cx, |board, cx| {
                let shown: Vec<String> = board.snap.tasks.iter().map(card_key).collect(); // the order on screen
                board.apply(snap);
                if result.is_ok() && action.takes_text() && board.draft_for == key {
                    board.comment.update(cx, |b, cx| b.clear(cx)); // posted: the box is empty for the next one
                }
                // the green line, kept to one: what `task` printed first
                let done = result.as_ref().ok().map(|out| {
                    match out.lines().map(str::trim).find(|l| !l.is_empty()) {
                        Some(first) => format!("✓ #{card} {}: done · {first}", action.label()),
                        None => format!("✓ #{card} {}: done", action.label()),
                    }
                });
                let fresh = board.snap.tasks.iter().find(|t| card_key(t) == key).cloned();
                let here = board.decision.as_ref().is_some_and(|d| d.key == key);
                if let Some(d) = board.decision.as_mut().filter(|d| d.key == key) {
                    d.running = None;
                    d.outcome = Some((action, match result { Ok(o) => Outcome::Done(o), Err(e) => Outcome::Failed(e) }));
                    if let Some(t) = fresh {
                        d.task = t; // the card's new status (Ready after a send-back, wait for merge after Approve)
                    }
                } else if let Err(e) = &result {
                    eprintln!("task-gpui: {} on {key} failed: {e}", action.label());
                }
                if here && matches!(board.mode, Mode::Decision) {
                    match board.after_action(done.is_some(), decided, &shown, &key) {
                        // failed, or a note on a card not to decide: stay, with the comments as GitHub has them now
                        data::After::Stay => board.reread(cx),
                        next => board.decide_next(next, done.unwrap_or_default(), cx),
                    }
                }
                cx.notify();
            });
        }).detach();
        cx.notify();
    }

    /// After an action worked: the next card to decide opens, with `done`, the last card's result, in one line over
    /// it. When no other card waits for a decision, the board, with the same line.
    fn decide_next(&mut self, next: data::After, done: String, cx: &mut Context<Self>) {
        match next {
            data::After::Open(ix) => {
                self.selected = ix;
                self.list_scroll.scroll_to_item(ix, ScrollStrategy::Center);
                let t = self.snap.tasks[ix].clone();
                self.show_flash(done, cx);
                self.open_decision(t, cx);
            }
            _ => {
                self.show_flash(format!("{done} · nothing else to decide"), cx);
                self.mode = Mode::Board;
                self.decision = None;
            }
        }
        cx.notify();
    }

    fn quit(&mut self, _: &Quit, _: &mut Window, cx: &mut Context<Self>) {
        cx.quit();
    }

    /// The app has one window, so closing it ends the app too (on_window_closed in main()).
    fn close_window(&mut self, _: &CloseWindow, window: &mut Window, _: &mut Context<Self>) {
        window.remove_window();
    }

    // ---------- 5. render: pieces of the tree ----------

    fn header(&self) -> impl IntoElement {
        let count = |s: &str| self.snap.tasks.iter().filter(|t| t.status == s).count();
        let needs: usize = NEEDS_USER.iter().map(|s| count(s)).sum();
        let age = if self.snap.fetched_at > 0.0 { data::ago(data::now() - self.snap.fetched_at) } else { "-".into() };
        div().flex().flex_wrap().items_center().gap_2().px_4().py_2().bg(rgb(PANEL)).border_b_1().border_color(rgb(LINE))
            .child(div().text_color(rgb(ACCENT)).font_weight(gpui::FontWeight::BOLD).child("task-hub"))
            .children(STATUSES.iter().filter(|s| **s != "Done").map(|s| {
                let n = count(s);
                badge(format!("{s} {n}"), if n == 0 { MUTED } else { status_color(s) })
            }))
            .child(div().flex_1())
            .child(div().text_xs().text_color(rgb(if needs > 0 { 0xf9e2af } else { MUTED }))
                .child(format!("needs you: {needs}")))
            .child(div().text_xs().text_color(rgb(MUTED)).child(format!(
                "local copy {age} ago{} · reload #{}",
                if self.snap.changed_since { " (changed since)" } else { "" },
                self.reloads,
            )))
    }

    fn task_list(&self, cx: &mut Context<Self>) -> impl IntoElement {
        // 6. uniform_list: the closure is asked only for the rows on screen (`range`)
        uniform_list("tasks", self.snap.tasks.len(), cx.processor(|this, range: std::ops::Range<usize>, _, cx| {
            range.map(|ix| {
                let t = &this.snap.tasks[ix];
                let selected = ix == this.selected;
                div().id(ix).w_full().h(px(ROW)).px_3().flex().items_center().gap_2().border_l_2()
                    .border_color(if selected { rgb(ACCENT) } else { rgba(0) })
                    .when(selected, |d| d.bg(rgb(LINE)))
                    .hover(|d| d.bg(rgba((LINE << 8) | 0x88)))
                    .cursor_pointer()
                    .on_click(cx.listener(move |this, _, _, cx| {
                        this.selected = ix;
                        cx.notify();
                    }))
                    .child(div().w(px(40.)).flex_none().text_color(rgb(MUTED)).child(format!("#{}", t.id)))
                    .child(div().w(px(130.)).flex_none().flex().child(badge(t.shown_status(), status_color(&t.status))))
                    .child(div().flex_1().min_w_0().overflow_hidden().child(one_line(t.title.clone())))
                    .when(t.running, |d| d.child(badge("● running", 0xa6e3a1)))
            }).collect::<Vec<_>>()
        }))
        .track_scroll(self.list_scroll.clone())
        .size_full()
    }

    /// The list's pane when it is as tall as its cards (the narrow layout) and there are none.
    fn no_tasks() -> impl IntoElement {
        div().h(px(ROW)).px_4().flex().items_center().text_color(rgb(MUTED)).child("no open tasks")
    }

    fn details(&self, narrow: bool) -> impl IntoElement {
        let panel = div().id("details").size_full().overflow_y_scroll().p_4().flex().flex_col().gap_3();
        let Some(t) = self.task() else {
            // narrow: the list above says it (no_tasks)
            return panel.when(!narrow, |d| d.child(div().text_color(rgb(MUTED)).child("no open tasks")));
        };
        let field = |(label, value): (&'static str, &str)| {
            div().flex().gap_3().text_sm()
                .child(div().w(px(80.)).flex_none().text_color(rgb(MUTED)).child(label))
                .child(div().flex_1().min_w_0().child(if value.is_empty() { "-".to_string() } else { value.to_string() }))
        };
        panel
            .child(div().text_lg().font_weight(gpui::FontWeight::SEMIBOLD).child(format!("#{} {}", t.id, t.title)))
            .child(div().flex().gap_2().child(badge(t.shown_status(), status_color(&t.status)))
                .when(t.running, |d| d.child(badge("● running", 0xa6e3a1))))
            .children(t.shown_fields().into_iter().map(field))
            .child(div().h(px(1.)).bg(rgb(LINE)))
            // the Goal, as markdown: parsed on the background thread (data::load), only turned into elements here
            .child(div().flex().flex_col().gap_2().children(markdown::render(&t.doc, "details")))
    }

    fn events(&self, narrow: bool, cx: &mut Context<Self>) -> impl IntoElement {
        let only = self.events_of();
        let shown = data::shown_events(&self.snap.events, only);
        // an id per filter: gpui keeps a list's scroll offset under its id, so another card's events start at the top
        let id = SharedString::from(format!("events-{}", only.unwrap_or("all")));
        let list = if shown.is_empty() {
            div().px_4().text_color(rgb(MUTED)).child(data::no_events(only)).into_any_element()
        } else {
            uniform_list(id, shown.len(), cx.processor(move |this, range: std::ops::Range<usize>, _, _| {
                let now = data::now();
                range.map(|ix| {
                    let e = &this.snap.events[shown[ix]];
                    let exact = SharedString::from(data::event_time(&e.time));
                    div().id(ix).w_full().h(px(24.)).px_4().flex().items_center().gap_3().text_sm()
                        .child(div().id("time").w(px(70.)).flex_none().overflow_hidden().whitespace_nowrap().text_color(rgb(MUTED))
                            .child(data::event_age(&e.time, now))
                            .tooltip(move |_, cx| cx.new(|_| Tip(exact.clone())).into()))
                        .child(div().w(px(40.)).flex_none().text_color(rgb(MUTED)).child(format!("#{}", e.id)))
                        .child(div().w(px(120.)).flex_none().flex().child(badge(e.event.clone(), status_color(&e.event))))
                        .child(div().flex_1().min_w_0().overflow_hidden().child(one_line(e.title.clone())))
                        .when(!narrow, |d| d.child(div().w(px(300.)).flex_none().overflow_hidden().text_xs().text_color(rgb(MUTED))
                            .child(one_line(e.detail.clone()))))
                }).collect::<Vec<_>>()
            })).flex_1().into_any_element()
        };
        div().h(px(180.)).flex_none().flex().flex_col().border_t_1().border_color(rgb(LINE)).bg(rgb(PANEL))
            .child(div().px_4().py_1().text_xs().text_color(rgb(MUTED)).child(data::events_title(only)))
            .child(list)
    }

    /// The last card's result, one green line at the top, after the decision view moved on (`show_flash`).
    fn flash_bar(&self) -> Option<gpui::AnyElement> {
        self.flash.as_ref().map(|(_, line)| {
            div().flex_none().w_full().min_w_0().px_4().py_1().bg(tint(GREEN)).border_b_1().border_color(rgb(GREEN))
                .text_color(rgb(GREEN)).overflow_hidden().child(one_line(line.clone())).into_any_element()
        })
    }

    fn footer(&self, hint: &'static str) -> impl IntoElement {
        div().px_4().py_1().text_xs().text_color(rgb(MUTED)).bg(rgb(PANEL)).border_t_1().border_color(rgb(LINE)).child(hint)
    }

    fn doc(&self, title: &SharedString, url: &str, doc: &Arc<Vec<markdown::Block>>) -> impl IntoElement {
        div().flex_1().min_h_0().flex().flex_col()
            .child(div().px_4().py_2().bg(rgb(PANEL)).border_b_1().border_color(rgb(LINE)).flex().gap_3()
                .child(div().flex_1().min_w_0().overflow_hidden().text_color(rgb(ACCENT)).child(one_line(title.clone())))
                .child(div().flex_none().max_w(relative(0.4)).overflow_hidden().text_xs().text_color(rgb(MUTED)).child(one_line(url.to_string()))))
            .child(div().id("doc").flex_1().min_h_0().overflow_y_scroll().track_scroll(&self.doc_scroll)
                // a reading column: long lines are hard to read, so at most ~760px wide, centered
                .child(div().w_full().flex().justify_center().py_6()
                    .child(div().w_full().min_w_0().max_w(px(760.)).px_6().flex().flex_col().gap_3().text_base()
                        .children(markdown::render(doc, "doc")))))
    }

    /// The decision view, top to bottom in the order a decision needs: status and verdict, Blocked, Summary, How to
    /// check it yourself, Please review as a checklist, then Details, Learning route and the comments folded.
    /// Every section is a direct child of the scroll column, so `ScrollHandle::scroll_to_item` can reach an item.
    fn decision_view(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let panel = self.action_panel(window, cx);
        let left = self.decision.as_ref().map_or(0, |d| self.left_to_decide(&d.key));
        let Some(d) = self.decision.as_mut() else { return div().into_any_element() };
        let note_only = d.note_only();
        let t = &d.task;
        // a card not to decide shows no report sections: an older run's report is one of its comments
        let parsed = d.loaded.as_ref().and_then(|l| l.report.as_ref()).filter(|_| !note_only);
        // a checklist item's text gets a definite width: in a flex row, gpui laid it out wider than its box.
        // The column (at most COLUMN) less the section's padding (2 x 24), the box (28), the gap (8), the item's
        // padding and border (2 x 4 + 2 x 1).
        let item_w = window.viewport_size().width.min(px(COLUMN)) - px(48. + 28. + 8. + 10.);
        let pr = d.pr();

        // the header: what the card is, the verdict, the PR, and where the comments came from
        let verdict = parsed.and_then(|p| p.report.verdict.clone());
        let verdict_color = |v: &str| match v {
            "pass" => 0xa6e3a1,
            "needs changes" => 0xfab387,
            "blocked" => 0xf38ba8,
            _ => MUTED,
        };
        let counts = verdict.as_ref().and_then(|v| match (v.blocking, v.minor) {
            (Some(b), Some(m)) => Some(format!("{b} blocking · {m} minor")),
            _ => None,
        });
        let pr_url = pr.clone();
        let header = div().px_4().py_2().bg(rgb(PANEL)).border_b_1().border_color(rgb(LINE)).flex().flex_col().gap_1()
            .child(div().flex().items_center().gap_3()
                .child(div().text_color(rgb(ACCENT)).font_weight(gpui::FontWeight::SEMIBOLD).overflow_hidden()
                    .child(one_line(format!("#{} {}", t.id, t.title))))
                .child(div().flex_1())
                .child(div().text_xs().text_color(rgb(MUTED)).flex_none().child(d.note.clone())))
            .child(div().flex().flex_wrap().items_center().gap_2()
                .child(badge(t.status.clone(), status_color(&t.status)))
                // how many other cards wait for a decision: an action that works moves on to the next (not from a
                // card not to decide, where a Note stays)
                .when(!note_only, |h| h.child(div().id("dv-left").flex_none().text_xs()
                    .text_color(rgb(if left > 0 { 0xf9e2af } else { MUTED }))
                    .child(if left > 0 { format!("{left} more to decide") } else { "no other card to decide".into() })))
                .children(verdict.as_ref().map(|v| badge(format!("review: {}", v.verdict), verdict_color(&v.verdict))))
                .children(counts.map(|c| div().text_xs().text_color(rgb(MUTED)).child(c)))
                .child(if pr.is_empty() {
                    div().id("dv-pr").text_xs().text_color(rgb(MUTED)).child("no PR")
                } else {
                    div().id("dv-pr").text_xs().text_color(rgb(ACCENT)).cursor_pointer().underline().child(pr.clone())
                        .on_click(move |_, _, cx| cx.open_url(&pr_url))
                }))
            // the PR's size, one line: read with `gh pr view` when the view opened; a click opens the file list
            .children(match &d.diff {
                Diff::NoPr => None,
                Diff::Reading => Some(div().id("dv-diff").text_xs().text_color(rgb(MUTED)).child("reading the PR's changes…")),
                Diff::Read(x) => Some(div().id("dv-diff").flex().gap_2().text_xs().cursor_pointer()
                    .child(div().text_color(rgb(TEXT)).child(x.summary()))
                    .when(!x.files.is_empty(), |r| r.child(div().text_color(rgb(MUTED)).child("f: the files")))
                    .on_click(cx.listener(|this, _, _, cx| this.fold(3, cx)))),
                Diff::Failed(e) => Some(div().id("dv-diff").min_w_0().overflow_hidden().text_xs().text_color(rgb(RED))
                    .child(one_line(format!("could not read the PR's changes: {e}")))),
            });

        // the scroll column: each child one section (or one checklist item), at most ~820px wide, centered
        let mut col: Vec<gpui::AnyElement> = vec![];
        let section = || div().w_full().px_6().flex().flex_col().gap_2();
        let title = |s: &str| div().text_xs().font_weight(gpui::FontWeight::BOLD).text_color(rgb(MUTED)).child(s.to_uppercase());
        let md = |doc: &Md, scope: &str| div().flex().flex_col().gap_2().children(markdown::render(doc, scope));
        // the folded sections: a click on the title, or its key, opens and closes it
        let fold = |which: usize, label: String, key: &str, open: bool| {
            div().id(("dv-fold", which)).w_full().px_6().pt_2().cursor_pointer()
                .child(div().flex().gap_2().items_center().py_1().border_b_1().border_color(rgb(LINE))
                    .child(div().text_color(rgb(ACCENT)).child(if open { "▾" } else { "▸" }))
                    .child(div().font_weight(gpui::FontWeight::SEMIBOLD).child(label))
                    .child(div().flex_1())
                    .child(div().text_xs().text_color(rgb(MUTED)).child(key.to_string())))
                .on_click(cx.listener(move |this, _, _, cx| this.fold(which, cx)))
        };
        // under the header's size line: the PR's changed files, folded like Details (path, + and -, one row each)
        if let Diff::Read(x) = &d.diff {
            if !x.files.is_empty() {
                let label = format!("Files changed ({}{})", x.changed_files, x.listed().map(|l| format!(", {l}")).unwrap_or_default());
                col.push(fold(3, label, "f", d.open[3]).into_any_element());
                if d.open[3] {
                    col.push(section().pt_2().gap_1().children(x.files.iter().map(|f| {
                        div().w_full().min_w_0().flex().items_center().gap_3()
                            .child(div().flex_1().min_w_0().overflow_hidden().font_family("monospace").child(one_line(f.path.clone())))
                            .child(div().flex_none().text_color(rgb(GREEN)).child(format!("+{}", f.additions)))
                            .child(div().flex_none().text_color(rgb(RED)).child(format!("\u{2212}{}", f.deletions)))
                    })).into_any_element());
                }
            }
        }
        // a Backlog card has no run yet: what you approve is its Goal, shown first, before the comments are read
        let backlog = t.status == "Backlog";
        if backlog {
            col.push(section().child(title("Goal: approving moves the card to Ready (a)"))
                .child(md(&t.doc, "dv-goal")).into_any_element());
        } else if note_only {
            col.push(section().child(title(&format!("Goal · {}: write a note below (m), nothing else changes", t.status)))
                .child(md(&t.doc, "dv-goal")).into_any_element());
        }
        let Some(l) = d.loaded.as_ref() else {
            col.push(section().text_color(rgb(MUTED)).child(d.note.clone()).into_any_element());
            d.first_item = usize::MAX / 2;
            return Self::decision_frame(header, col, &d.scroll, panel, window).into_any_element();
        };
        match parsed {
            None if backlog || note_only => {}
            None => col.push(section().text_color(rgb(MUTED))
                .child("No task-hub report on this Issue yet. The comments are below.").into_any_element()),
            Some(p) => {
                if !p.report.blocked.is_empty() {
                    col.push(section().child(div().p_3().rounded_md().border_1().border_color(rgb(0xf38ba8))
                        .bg(tint(0xf38ba8)).flex().flex_col().gap_2()
                        .child(title("Blocked: what it needs from you")).child(md(&p.blocked, "dv-blocked"))).into_any_element());
                }
                if !p.report.summary.is_empty() {
                    col.push(section().child(title("Summary")).child(md(&p.summary, "dv-summary")).into_any_element());
                }
                if !p.report.how_to_check.is_empty() {
                    col.push(section().child(title("How to check it yourself"))
                        .child(div().p_3().rounded_md().border_1().border_color(rgb(ACCENT)).bg(tint(ACCENT))
                            .child(md(&p.how_to_check, "dv-check"))).into_any_element());
                }
                if !p.review.is_empty() {
                    let done = p.review.iter().filter(|(i, _)| d.checked.contains(i)).count();
                    col.push(section().pt_2().child(title(&format!("Please review · {done}/{} checked (this machine only)",
                        p.review.len()))).into_any_element());
                }
            }
        }
        d.first_item = col.len();
        if let Some(p) = parsed {
            for (ix, (item, doc)) in p.review.iter().enumerate() {
                let on = d.checked.contains(item);
                let here = ix == d.cursor;
                col.push(section().child(div().flex().gap_2().p_1().rounded_md()
                    .border_1().border_color(if here { rgb(ACCENT) } else { rgba(0) })
                    .child(div().id(("dv-tick", ix)).w(px(28.)).flex_none().pt(px(2.)).cursor_pointer()
                        .child(div().size(px(18.)).rounded_sm().border_2().flex().items_center().justify_center()
                            .text_xs().font_weight(gpui::FontWeight::BOLD)
                            .border_color(rgb(if on { 0xa6e3a1 } else { MUTED }))
                            .when(on, |b| b.bg(rgb(0xa6e3a1)).text_color(rgb(BG)).child("✓")))
                        .on_click(cx.listener(move |this, _, _, cx| this.tick(ix, cx))))
                    .child(div().w(item_w).flex_none().when(on, |d| d.text_color(rgb(MUTED)))
                        .child(md(doc, &format!("dv-item-{ix}"))))).into_any_element());
            }
        }

        let has_details = parsed.map_or(false, |p| !p.report.details.is_empty() || !p.report.automated_review.is_empty());
        if has_details {
            col.push(fold(0, "Details".into(), "d", d.open[0]).into_any_element());
            if d.open[0] {
                let p = parsed.expect("has_details");
                col.push(section().pt_2().child(md(&p.details, "dv-details"))
                    .when(!p.report.automated_review.is_empty(), |s| s.child(title("Automated review"))
                        .child(md(&p.automated_review, "dv-auto"))).into_any_element());
            }
        }
        if parsed.map_or(false, |p| !p.report.learning_route.is_empty()) {
            col.push(fold(1, "Learning route".into(), "shift-l", d.open[1]).into_any_element());
            if d.open[1] {
                col.push(section().pt_2().child(md(&parsed.expect("route").learning_route, "dv-route")).into_any_element());
            }
        }
        let c = &l.comments;
        let more = if c.total as usize > c.list.len() { format!(", the last {} of {}", c.list.len(), c.total) } else { String::new() };
        col.push(fold(2, format!("Comments ({}{more}), oldest first", c.list.len()), "c", d.open[2]).into_any_element());
        if d.open[2] {
            for (ix, (comment, doc)) in c.list.iter().zip(&l.docs).enumerate() {
                let (kind, color) = match comment.kind {
                    report::Kind::Report => ("task-hub report", 0xcba6f7),
                    report::Kind::Replan => ("task-hub replan", 0xfab387),
                    report::Kind::Human => ("comment", 0x94e2d5),
                };
                col.push(section().pt_2().child(div().p_3().rounded_md().border_1().border_color(rgb(LINE)).flex().flex_col().gap_2()
                    .child(div().flex().gap_2().items_center().text_xs()
                        .child(badge(kind, color))
                        .child(div().text_color(rgb(TEXT)).child(comment.author.clone()))
                        .child(div().text_color(rgb(MUTED)).child(comment.created_at.replace('T', " ").trim_end_matches('Z').to_string())))
                    .child(md(doc, &format!("dv-c-{ix}")))).into_any_element());
            }
        }
        col.push(div().h(px(40.)).into_any_element());
        Self::decision_frame(header, col, &d.scroll, panel, window).into_any_element()
    }

    /// The sections stacked in a plain (block, not flex) scroll area, each a direct child. In a flex column or a
    /// centering flex row, gpui measured wrapped text at its one-line width, and each section overlapped the next.
    /// So the column is centered with padding from the window's width instead.
    fn decision_frame(header: impl IntoElement, col: Vec<gpui::AnyElement>, scroll: &ScrollHandle,
                      panel: gpui::AnyElement, window: &Window) -> impl IntoElement {
        let side = ((window.viewport_size().width - px(COLUMN)) / 2.).max(px(0.));
        div().flex_1().min_h_0().flex().flex_col()
            .child(header)
            .child(div().id("decision").flex_1().min_h_0().overflow_y_scroll().track_scroll(scroll).pl(side).pt_2()
                .children(col.into_iter().map(|c| div().w_full().max_w(px(COLUMN)).pt_3().child(c))))
            .child(div().flex_none().pl(side).py_2().bg(rgb(PANEL)).border_t_1().border_color(rgb(LINE))
                .child(div().w_full().max_w(px(COLUMN)).px_6().child(panel)))
    }

    /// Under the decision view, always in sight: the comment box, the actions that apply to this card, and the
    /// confirmation, the running command or the last result.
    fn action_panel(&self, window: &Window, cx: &mut Context<Self>) -> gpui::AnyElement {
        let Some(d) = self.decision.as_ref() else { return div().into_any_element() };
        let note_only = d.note_only();
        let program = actions::program();
        let has_pr = !d.pr().is_empty();
        let busy = d.running.is_some();
        let button = |action: Action, color: u32| {
            let on = action.applies(&d.task.status, has_pr) && !busy;
            div().id(SharedString::from(format!("act-{}", action.key()))).px_3().py_1().rounded_md().border_1()
                .text_sm()
                .border_color(rgb(if on { color } else { LINE }))
                .text_color(rgb(if on { color } else { MUTED }))
                .when(on, |b| b.bg(tint(color)).cursor_pointer().hover(|h| h.bg(rgba((color << 8) | 0x55))))
                .child(format!("{} ({})", action.label(), action.key()))
                .when(on, |b| b.on_click(cx.listener(move |this, _, window, cx| this.request(action, window, cx))))
        };
        let focused = self.comment.read(cx).focus_handle.is_focused(window);
        let status = if let Some(a) = d.confirm {
            let what = match a {
                Action::Approve => format!("Approve #{}: its PR joins the merge queue.", d.task.id),
                // what `task start` does to a Backlog card (bin/task_hub.py cmd_start, then sync)
                Action::Start => format!("Approve #{}: the card moves to Ready, and its run starts on this machine now \
                    if a slot is free and it waits for no other card; otherwise it starts later (task watch or the \
                    next task).", d.task.id),
                _ => format!("Send #{} back: your comment goes on the Issue and the card runs again with it.", d.task.id),
            };
            div().p_2().rounded_md().border_1().border_color(rgb(0xfab387)).bg(tint(0xfab387)).flex().flex_col().gap_1()
                .child(div().child(what))
                .child(div().text_xs().text_color(rgb(MUTED)).child(format!("runs `{}`", a.command_line(&program, &d.task.id))))
                .child(div().flex().gap_2().items_center()
                    .child(div().id("confirm-yes").px_3().rounded_md().bg(rgb(0xfab387)).text_color(rgb(BG)).cursor_pointer()
                        .child("Yes (y / Enter)")
                        .on_click(cx.listener(|this, _, window, cx| this.confirm(&Confirm, window, cx))))
                    .child(div().id("confirm-no").px_3().rounded_md().border_1().border_color(rgb(LINE)).cursor_pointer()
                        .child("No (Esc)")
                        .on_click(cx.listener(|this, _, _, cx| {
                            if let Some(d) = this.decision.as_mut() {
                                d.confirm = None;
                            }
                            cx.notify();
                        }))))
                .into_any_element()
        } else if let Some(a) = d.running {
            div().text_color(rgb(ACCENT)).child(format!("running `{}`…", a.command_line(&program, &d.task.id))).into_any_element()
        } else if let Some((a, r)) = &d.outcome {
            let (color, head, body) = match r {
                Outcome::Done(out) => (0xa6e3a1, format!("{}: done", a.label()), out.clone()),
                Outcome::Failed(e) => (0xf38ba8, format!("{}: failed", a.label()), e.clone()),
                Outcome::NotRun(why) => (0xf9e2af, format!("{}: not run", a.label()), why.clone()),
            };
            div().id("outcome").max_h(px(120.)).overflow_y_scroll().p_2().rounded_md().border_1().border_color(rgb(color))
                .bg(tint(color)).flex().flex_col()
                .child(div().font_weight(gpui::FontWeight::SEMIBOLD).text_color(rgb(color)).child(head))
                .children(body.lines().map(|l| div().text_xs().font_family("monospace").child(l.to_string())))
                .into_any_element()
        } else {
            div().into_any_element()
        };
        div().flex().flex_col().gap_2()
            .child(self.comment.clone())
            .child(div().flex().flex_wrap().items_center().gap_2()
                // Approve (Ready) on a Backlog card, Approve (merge) on the rest: one first button, one key (a).
                // A card not to decide gets Note only: neither of the others applies to it
                .when(!note_only, |r| r.child(button(Action::approval(&d.task.status), 0xa6e3a1))
                    .child(button(Action::SendBack, 0xfab387)))
                .child(button(Action::Note, ACCENT))
                .child(div().flex_1())
                .child(div().text_xs().text_color(rgb(MUTED)).child(if focused {
                    "typing · Esc leaves the box"
                } else {
                    "e: write in the box"
                })))
            .child(status)
            .into_any_element()
    }

    fn reader(&self, title: &SharedString, lines: &Rc<Vec<SharedString>>, top: usize) -> impl IntoElement {
        let lines = lines.clone();
        div().flex_1().flex().flex_col()
            .child(div().px_4().py_2().bg(rgb(PANEL)).border_b_1().border_color(rgb(LINE)).flex().gap_3()
                .child(div().text_color(rgb(ACCENT)).child(title.clone()))
                .child(div().text_color(rgb(MUTED)).child(format!("line {}", top + 1))))
            // 6 again: a 50k-line log is fine; only ~40 rows are ever built per frame
            .child(uniform_list("reader", lines.len(), move |range: std::ops::Range<usize>, _, _| {
                range.map(|ix| {
                    div().id(ix).h(px(20.)).px_4().flex().gap_3().font_family("monospace").text_sm()
                        .child(div().w(px(56.)).flex_none().text_color(rgb(MUTED)).child(format!("{:>5}", ix + 1)))
                        .child(div().whitespace_nowrap().child(lines[ix].clone()))
                }).collect::<Vec<_>>()
            }).track_scroll(self.reader_scroll.clone()).flex_1())
    }
}

impl Render for Board {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let root = div()
            .key_context(CONTEXT)       // the bindings in keymap() apply inside this element...
            .track_focus(&self.focus)   // ...when focus is inside it
            .on_action(cx.listener(Self::select_next))
            .on_action(cx.listener(Self::select_prev))
            .on_action(cx.listener(Self::page_down))
            .on_action(cx.listener(Self::page_up))
            .on_action(cx.listener(Self::top))
            .on_action(cx.listener(Self::bottom))
            .on_action(cx.listener(Self::open_issue))
            .on_action(cx.listener(Self::open_log))
            .on_action(cx.listener(Self::open_browser))
            .on_action(cx.listener(Self::back))
            .on_action(cx.listener(Self::reload))
            .on_action(cx.listener(Self::quit))
            .on_action(cx.listener(Self::close_window))
            .on_action(cx.listener(Self::toggle_issue))
            .on_action(cx.listener(Self::next_item))
            .on_action(cx.listener(Self::prev_item))
            .on_action(cx.listener(Self::toggle_tick))
            .on_action(cx.listener(Self::fold_details))
            .on_action(cx.listener(Self::fold_route))
            .on_action(cx.listener(Self::fold_comments))
            .on_action(cx.listener(Self::filter_or_files))
            .on_action(cx.listener(Self::edit_comment))
            .on_action(cx.listener(Self::leave_box))
            .on_action(cx.listener(Self::approve))
            .on_action(cx.listener(Self::send_back))
            .on_action(cx.listener(Self::note))
            .on_action(cx.listener(Self::confirm))
            .size_full().flex().flex_col().bg(rgb(BG)).text_color(rgb(TEXT)).text_sm()
            // gpui's Linux UI font is IBM Plex Sans; without it, the fallback has no bold face and **bold** renders
            // regular. Noto Sans has Bold (and Noto Sans CJK covers Japanese). macOS keeps its system font.
            .when(cfg!(target_os = "linux"), |d| d.font_family("Noto Sans"));

        if let Mode::Doc { title, url, doc, from_decision } = &self.mode {
            return root
                .child(self.doc(title, url, doc))
                .child(self.footer(if *from_decision {
                    "the Goal · i or esc back to the decision · j/k scroll · space/pgup page · b PR · q quit"
                } else {
                    "j/k scroll · space/pgup page · g/G top/bottom · b browser · esc back · q quit"
                }));
        }

        if matches!(self.mode, Mode::Decision) {
            let typing = self.comment.read(cx).focus_handle.is_focused(window);
            let backlog = self.decision.as_ref().is_some_and(|d| d.task.status == "Backlog");
            let note_only = self.decision.as_ref().is_some_and(|d| d.note_only());
            return root
                .children(self.flash_bar())
                .child(self.decision_view(window, cx))
                .child(self.footer(if typing {
                    "comment box: keys type into it · enter new line · ctrl-v paste · esc leave the box (the text stays)"
                } else if backlog {
                    "a approve (Ready) · e write · m note · c comments · i Goal · b Issue · r re-read · esc back"
                } else if note_only {
                    "e write · m note · c comments · f files · i Goal · b PR or Issue · r re-read · esc back"
                } else {
                    "e write · a approve · s send back · m note · n/N item · x tick · d details · L route · c comments · f files · i Goal · b PR · r re-read · esc back"
                }));
        }

        if let Mode::Reader { title, lines, top } = &self.mode {
            return root
                .child(self.reader(title, lines, *top))
                .child(self.footer("j/k line · space/pgup page · g/G top/bottom · esc back · q quit"));
        }

        if let Some(err) = &self.snap.error {
            return root.child(self.header()).child(
                div().flex_1().flex().items_center().justify_center().text_color(rgb(0xf38ba8)).child(err.clone()));
        }

        // 7. responsive layout: under 1000px wide the details go under the list, as in task-rs's TUI
        let narrow = window.viewport_size().width < px(1000.);
        let (rows, most) = list_height(self.snap.tasks.len());
        let list = if narrow && self.snap.tasks.is_empty() {
            Self::no_tasks().into_any_element()
        } else {
            self.task_list(cx).into_any_element()
        };
        root.children(self.flash_bar())
            .child(self.header())
            .child(div().flex_1().min_h_0().flex().when(narrow, |d| d.flex_col())
                .child(div().when(narrow, |d| d.h(rows).max_h(most).flex_none().w_full()).when(!narrow, |d| d.w(relative(0.5)).h_full())
                    .border_r_1().border_b_1().border_color(rgb(LINE)).child(list))
                .child(div().flex_1().min_h_0().min_w_0().child(self.details(narrow))))
            .child(self.events(narrow, cx))
            .child(self.footer("j/k move · enter decide (Backlog, In review, Blocked, wait for merge) or note (the rest) · i issue · l log · f events of this card / all · b browser · r reload · q quit"))
    }
}

// ---------- main ----------

fn main() {
    Application::new().run(|cx: &mut App| {
        cx.bind_keys(keymap());
        // macOS keeps an app running without windows, and this one has no way to open another: end it with its last
        // window, however that was closed (secondary-w or the title bar's button)
        cx.on_window_closed(|cx| if cx.windows().is_empty() { cx.quit() }).detach();
        let bounds = Bounds::centered(None, size(px(1280.), px(820.)), cx);
        cx.open_window(
            WindowOptions {
                window_bounds: Some(WindowBounds::Windowed(bounds)),
                titlebar: Some(TitlebarOptions { title: Some("task-gpui".into()), ..Default::default() }),
                app_id: Some("task-gpui".into()),
                ..Default::default()
            },
            |window, cx| {
                let board = cx.new(Board::new);
                board.update(cx, |board, cx| board.open_at_start(cx));
                board.read(cx).focus.focus(window); // keys go nowhere until something has focus
                board
            },
        )
        .expect("could not open a window (GPUI needs Vulkan on Linux)");
        cx.activate(true);
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use gpui::{KeyContext, Keymap, Keystroke};

    /// Whether `key` runs `action` with the focus in these key contexts (outermost first).
    fn runs(key: &str, action: &dyn gpui::Action, contexts: &[&str]) -> bool {
        let stack: Vec<_> = contexts.iter().map(|c| KeyContext::parse(c).unwrap()).collect();
        let (found, _) = Keymap::new(keymap()).bindings_for_input(&[Keystroke::parse(key).unwrap()], &stack);
        found.first().is_some_and(|b| b.action().partial_eq(action))
    }

    /// What the layout makes of `list_height` in an area this tall (list and details together).
    fn laid_out(cards: usize, area: f32) -> Pixels {
        let (rows, most) = list_height(cards);
        rows.min(most.to_pixels(px(area).into(), px(16.)))
    }

    #[test]
    fn the_narrow_list_is_as_tall_as_its_cards_up_to_a_limit() {
        assert_eq!(laid_out(0, 500.), px(33.)); // "no open tasks": one row and the border
        assert_eq!(laid_out(1, 500.), px(33.));
        assert_eq!(laid_out(3, 500.), px(97.));
        assert_eq!(laid_out(6, 500.), px(193.));
        assert_eq!(laid_out(7, 500.), px(225.)); // 7 rows and the border are exactly 45% of 500
        assert_eq!(laid_out(8, 500.), px(225.)); // over the limit: it scrolls
        assert_eq!(laid_out(1000, 500.), px(225.));
    }

    #[test]
    fn quit_and_close_keys_work_on_the_board_and_in_the_comment_box() {
        let modifier = if cfg!(target_os = "macos") { "cmd" } else { "ctrl" };
        for contexts in [&[CONTEXT][..], &[CONTEXT, comment_box::CONTEXT]] {
            assert!(runs(&format!("{modifier}-q"), &Quit, contexts), "{contexts:?}");
            assert!(runs(&format!("{modifier}-w"), &CloseWindow, contexts), "{contexts:?}");
            assert!(runs("ctrl-q", &Quit, contexts), "{contexts:?}");
        }
        // a plain q quits from the board only: in the box it is a letter
        assert!(runs("q", &Quit, &[CONTEXT]));
        assert!(!runs("q", &Quit, &[CONTEXT, comment_box::CONTEXT]));
    }

    #[test]
    fn f_filters_the_events_but_is_a_letter_in_the_comment_box() {
        assert!(runs("f", &FilterOrFiles, &[CONTEXT]));
        assert!(!runs("f", &FilterOrFiles, &[CONTEXT, comment_box::CONTEXT]));
    }
}
