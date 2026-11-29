//! task-gpui: task-rs's board, rebuilt in GPUI to learn the framework. An experiment, read only.
//!
//! The GPUI ideas in this file, in the order you meet them:
//!   1. actions! + KeyBinding  - keys are bound to named actions, in a key context ("Board"), not matched in a loop
//!   2. Board (an Entity)      - the one piece of state; GPUI owns it, we hold handles
//!   3. cx.spawn + background  - a watcher reads the files on a thread pool and pushes the result to the UI thread
//!   4. cx.notify()            - "my state changed": GPUI calls render() again on the next frame
//!   5. render()               - rebuilds the whole element tree from state, every time (cheap: elements are throwaway)
//!   6. uniform_list           - virtualized: only the visible rows are built, so a 50k-line log costs the same as 50
//!   7. flexbox styling        - Tailwind-like methods, laid out by Taffy; the narrow layout is one `.when(narrow, ..)`

mod data;
mod markdown;

use data::{Snapshot, NEEDS_USER, STATUSES};
use gpui::{
    actions, div, prelude::*, px, relative, rgb, rgba, uniform_list, App, Application, Bounds, Context, FocusHandle,
    KeyBinding, Rgba, ScrollStrategy, SharedString, Task, TitlebarOptions, UniformListScrollHandle, ScrollHandle, Window,
    WindowBounds, WindowOptions, size,
};
use std::rc::Rc;
use std::sync::Arc;
use std::time::Duration;

// ---------- 1. actions: what the user can do, independent of which key does it ----------

actions!(task_gpui, [SelectNext, SelectPrev, PageDown, PageUp, Top, Bottom, OpenIssue, OpenLog, OpenBrowser, Back, Reload, Quit]);

const CONTEXT: &str = "Board";

fn keymap() -> Vec<KeyBinding> {
    let c = Some(CONTEXT);
    vec![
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
        KeyBinding::new("q", Quit, c),
        KeyBinding::new("ctrl-q", Quit, c),
    ]
}

// ---------- colors (dark, Catppuccin-ish) ----------

const BG: u32 = 0x1e1e2e;
const PANEL: u32 = 0x181825;
const LINE: u32 = 0x313244;
const TEXT: u32 = 0xcdd6f4;
const MUTED: u32 = 0x7f849c;
const ACCENT: u32 = 0x89b4fa;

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

// ---------- 2. the state: one Entity ----------

enum Mode {
    Board,
    /// One task's Issue or log over the whole window. `lines` is shared, not copied, on each render.
    Reader { title: SharedString, lines: Rc<Vec<SharedString>>, top: usize },
    /// One task's Issue, rendered as markdown. Variable-height blocks, so a plain scrolling div, not a uniform_list.
    Doc { title: SharedString, url: String, doc: Arc<Vec<markdown::Block>> },
}

struct Board {
    snap: Snapshot,
    selected: usize,
    mode: Mode,
    focus: FocusHandle,
    list_scroll: UniformListScrollHandle,
    reader_scroll: UniformListScrollHandle,
    doc_scroll: ScrollHandle,
    reloads: u64,
    /// Held so it lives as long as the Board: dropping a gpui Task cancels it.
    _watcher: Task<()>,
}

impl Board {
    fn new(cx: &mut Context<Self>) -> Self {
        Board {
            snap: data::load(), // the first frame shows data, not a spinner
            selected: 0,
            mode: Mode::Board,
            focus: cx.focus_handle(),
            list_scroll: UniformListScrollHandle::new(),
            reader_scroll: UniformListScrollHandle::new(),
            doc_scroll: ScrollHandle::new(),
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
            Mode::Doc { .. } => {
                // pixels, not lines: one step is 40px, a page (30 steps) is capped to about one screen
                let step = if delta.abs() >= 30 { delta.signum() as f32 * 600. } else { delta as f32 * 40. };
                let max = self.doc_scroll.max_offset().height;
                let mut at = self.doc_scroll.offset();
                at.y = (at.y - px(step.clamp(-1e7, 1e7))).clamp(-max, px(0.)); // GPUI scroll offsets go negative
                self.doc_scroll.set_offset(at);
            }
        }
        cx.notify();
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

    fn open_issue(&mut self, _: &OpenIssue, _: &mut Window, cx: &mut Context<Self>) {
        let Some(t) = self.task() else { return };
        self.mode = Mode::Doc { title: format!("#{} {}", t.id, t.title).into(), url: t.url.clone(), doc: t.doc.clone() };
        self.doc_scroll = ScrollHandle::new();
        cx.notify();
    }

    fn open_log(&mut self, _: &OpenLog, _: &mut Window, cx: &mut Context<Self>) {
        let Some(t) = self.task().cloned() else { return };
        let lines = if t.log.is_empty() { vec!["no run log for this task yet".into()] } else { data::file_lines(&t.log) };
        self.open_reader(format!("#{} log · {} lines", t.id, lines.len()), lines, cx);
    }

    fn open_browser(&mut self, _: &OpenBrowser, _: &mut Window, cx: &mut Context<Self>) {
        if let Some(t) = self.task() {
            let url = if t.pr.is_empty() { t.url.clone() } else { t.pr.clone() };
            cx.open_url(&url);
        }
    }

    fn back(&mut self, _: &Back, _: &mut Window, cx: &mut Context<Self>) {
        self.mode = Mode::Board;
        cx.notify();
    }

    fn reload(&mut self, _: &Reload, _: &mut Window, cx: &mut Context<Self>) {
        self.apply(data::load());
        cx.notify();
    }

    fn quit(&mut self, _: &Quit, _: &mut Window, cx: &mut Context<Self>) {
        cx.quit();
    }

    // ---------- 5. render: pieces of the tree ----------

    fn header(&self) -> impl IntoElement {
        let count = |s: &str| self.snap.tasks.iter().filter(|t| t.status == s).count();
        let needs: usize = NEEDS_USER.iter().map(|s| count(s)).sum();
        let age = if self.snap.fetched_at > 0.0 { data::ago(data::now() - self.snap.fetched_at) } else { "-".into() };
        div().flex().items_center().gap_2().px_4().py_2().bg(rgb(PANEL)).border_b_1().border_color(rgb(LINE))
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
                div().id(ix).h(px(32.)).px_3().flex().items_center().gap_2().border_l_2()
                    .border_color(if selected { rgb(ACCENT) } else { rgba(0) })
                    .when(selected, |d| d.bg(rgb(LINE)))
                    .hover(|d| d.bg(rgba((LINE << 8) | 0x88)))
                    .cursor_pointer()
                    .on_click(cx.listener(move |this, _, _, cx| {
                        this.selected = ix;
                        cx.notify();
                    }))
                    .child(div().w(px(40.)).text_color(rgb(MUTED)).child(format!("#{}", t.id)))
                    .child(div().w(px(130.)).flex().child(badge(t.shown_status(), status_color(&t.status))))
                    .child(div().flex_1().truncate().child(t.title.clone()))
                    .when(t.running, |d| d.child(badge("● running", 0xa6e3a1)))
            }).collect::<Vec<_>>()
        }))
        .track_scroll(self.list_scroll.clone())
        .size_full()
    }

    fn details(&self) -> impl IntoElement {
        let panel = div().id("details").size_full().overflow_y_scroll().p_4().flex().flex_col().gap_3();
        let Some(t) = self.task() else {
            return panel.child(div().text_color(rgb(MUTED)).child("no open tasks"));
        };
        let field = |label: &'static str, value: &str| {
            div().flex().gap_3().text_sm()
                .child(div().w(px(80.)).flex_none().text_color(rgb(MUTED)).child(label))
                .child(div().flex_1().child(if value.is_empty() { "-".to_string() } else { value.to_string() }))
        };
        panel
            .child(div().text_lg().font_weight(gpui::FontWeight::SEMIBOLD).child(format!("#{} {}", t.id, t.title)))
            .child(div().flex().gap_2().child(badge(t.shown_status(), status_color(&t.status)))
                .when(t.running, |d| d.child(badge("● running", 0xa6e3a1))))
            .child(field("repo", &t.repo))
            .child(field("agent", &t.agent))
            .child(field("base", &t.base))
            .child(field("worktree", &t.worktree))
            .child(field("PR", &t.pr))
            .child(field("started", &t.started))
            .child(field("waits for", &t.waits_for))
            .child(div().h(px(1.)).bg(rgb(LINE)))
            // the Goal, as markdown: parsed on the background thread (data::load), only turned into elements here
            .child(div().flex().flex_col().gap_2().children(markdown::render(&t.doc, "details")))
    }

    fn events(&self, cx: &mut Context<Self>) -> impl IntoElement {
        div().h(px(180.)).flex_none().flex().flex_col().border_t_1().border_color(rgb(LINE)).bg(rgb(PANEL))
            .child(div().px_4().py_1().text_xs().text_color(rgb(MUTED)).child("EVENTS"))
            .child(uniform_list("events", self.snap.events.len(), cx.processor(|this, range: std::ops::Range<usize>, _, _| {
                range.map(|ix| {
                    let e = &this.snap.events[ix];
                    div().id(ix).h(px(24.)).px_4().flex().items_center().gap_3().text_sm()
                        .child(div().w(px(90.)).flex_none().text_color(rgb(MUTED)).child(e.time.clone()))
                        .child(div().w(px(40.)).flex_none().text_color(rgb(MUTED)).child(format!("#{}", e.id)))
                        .child(div().w(px(120.)).flex_none().flex().child(badge(e.event.clone(), status_color(&e.event))))
                        .child(div().flex_1().truncate().child(e.title.clone()))
                        .child(div().w(px(300.)).flex_none().truncate().text_xs().text_color(rgb(MUTED)).child(e.detail.clone()))
                }).collect::<Vec<_>>()
            })).flex_1())
    }

    fn footer(&self, hint: &'static str) -> impl IntoElement {
        div().px_4().py_1().text_xs().text_color(rgb(MUTED)).bg(rgb(PANEL)).border_t_1().border_color(rgb(LINE)).child(hint)
    }

    fn doc(&self, title: &SharedString, url: &str, doc: &Arc<Vec<markdown::Block>>) -> impl IntoElement {
        div().flex_1().min_h_0().flex().flex_col()
            .child(div().px_4().py_2().bg(rgb(PANEL)).border_b_1().border_color(rgb(LINE)).flex().gap_3()
                .child(div().text_color(rgb(ACCENT)).child(title.clone()))
                .child(div().flex_1())
                .child(div().text_xs().text_color(rgb(MUTED)).child(url.to_string())))
            .child(div().id("doc").flex_1().min_h_0().overflow_y_scroll().track_scroll(&self.doc_scroll)
                // a reading column: long lines are hard to read, so at most ~760px wide, centered
                .child(div().w_full().flex().justify_center().py_6()
                    .child(div().w_full().max_w(px(760.)).px_6().flex().flex_col().gap_3().text_base()
                        .children(markdown::render(doc, "doc")))))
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
            .size_full().flex().flex_col().bg(rgb(BG)).text_color(rgb(TEXT)).text_sm()
            // gpui's Linux UI font is IBM Plex Sans; without it, the fallback has no bold face and **bold** renders
            // regular. Noto Sans has Bold (and Noto Sans CJK covers Japanese). macOS keeps its system font.
            .when(cfg!(target_os = "linux"), |d| d.font_family("Noto Sans"));

        if let Mode::Doc { title, url, doc } = &self.mode {
            return root
                .child(self.doc(title, url, doc))
                .child(self.footer("j/k scroll · space/pgup page · g/G top/bottom · b browser · esc back · q quit"));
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
        root.child(self.header())
            .child(div().flex_1().min_h_0().flex().when(narrow, |d| d.flex_col())
                .child(div().when(narrow, |d| d.h(relative(0.45)).w_full()).when(!narrow, |d| d.w(relative(0.5)).h_full())
                    .border_r_1().border_b_1().border_color(rgb(LINE)).child(self.task_list(cx)))
                .child(div().flex_1().min_h_0().min_w_0().child(self.details())))
            .child(self.events(cx))
            .child(self.footer("j/k move · enter issue · l log · b browser · r reload · q quit · (mouse works too)"))
    }
}

// ---------- main ----------

fn main() {
    Application::new().run(|cx: &mut App| {
        cx.bind_keys(keymap());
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
                board.read(cx).focus.focus(window); // keys go nowhere until something has focus
                board
            },
        )
        .expect("could not open a window (GPUI needs Vulkan on Linux)");
        cx.activate(true);
    });
}

