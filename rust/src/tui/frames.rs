//! `task-rs tui --frames`: the same screen for another program, which draws it and passes the keys on (a Rex block).
//! No terminal: one JSON object per line, what happened on stdin and the screens on stdout. The format is in
//! rust/README.md; a change that breaks its readers raises VERSION.
//!
//! Only the way in and out is here. App draws the screen (into memory) and takes the keys, clicks and pastes, as in a
//! terminal, so both look and act the same.

use super::{App, Events};
use crate::{children, report, shown_status};
use ratatui::backend::TestBackend;
use ratatui::buffer::{Buffer, Cell, CellWidth};
use ratatui::crossterm::event::{Event, KeyCode, KeyEvent, KeyModifiers, MouseButton, MouseEvent, MouseEventKind};
use ratatui::layout::Position;
use ratatui::style::{Color, Modifier};
use ratatui::Terminal;
use serde_json::{json, Map, Value};
use std::collections::VecDeque;
use std::io::{self, BufRead, Write};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender};
use std::thread;
use std::time::{Duration, Instant};

const VERSION: u32 = 1;
const MOST: u16 = 1000; // columns or rows: a size beyond it is a broken line, not a screen to make room for
const NOTCHES: f64 = 50.0; // the most one line scrolls
const TICK: Duration = Duration::from_millis(500); // as main_loop: how often the files are looked at
const LAST_WORDS: Duration = Duration::from_secs(1); // for the last line, when nobody reads stdout any more
const NO_LAZYGIT: &str = "Lazygit needs a terminal: run `task-rs tui` in one and press g there";

// ---------- in: what the other program says ----------

#[derive(Clone, Copy)]
enum About {
    Cards,
    Detail,
}

enum Said {
    Size(u16, u16),
    /// Together, so that the first letter of a text knows that more came with it.
    Events(Vec<Event>),
    /// Go to this card: on the board, or (true) open, as Enter on it does.
    Go(String, bool),
    /// It wants to know something that is no screen.
    Asks(About),
    End,
    /// Not the other program but our writer: the screen of this number, or a newer one, is on stdout.
    Written(u64),
}

/// A whole number that fits, also as 80.0: some JSON writers have only that.
fn whole(v: &Value) -> Option<u16> {
    v.as_f64().filter(|n| n.fract() == 0.0 && (0.0..=f64::from(u16::MAX)).contains(n)).map(|n| n as u16)
}

/// What a line says; None for a broken line, or one of a kind this version does not know.
fn read_line(line: &[u8]) -> Option<Said> {
    let v: Value = serde_json::from_slice(line).ok()?;
    let mut modifiers = KeyModifiers::NONE;
    for (name, modifier) in [("ctrl", KeyModifiers::CONTROL), ("alt", KeyModifiers::ALT), ("shift", KeyModifiers::SHIFT)] {
        modifiers.set(modifier, v[name] == true);
    }
    match v["type"].as_str()? {
        "size" => Some((whole(&v["cols"])?, whole(&v["rows"])?)).filter(|(c, r)| *c <= MOST && *r <= MOST)
            .map(|(cols, rows)| Said::Size(cols, rows)),
        "key" => keys(&v, modifiers).map(|codes| {
            Said::Events(codes.into_iter().map(|c| Event::Key(KeyEvent::new(c, modifiers))).collect())
        }),
        "paste" => Some(Said::Events(vec![Event::Paste(v["text"].as_str()?.to_string())])),
        "mouse" => {
            let (column, row) = (whole(&v["x"])?, whole(&v["y"])?);
            let kinds = match v["action"].as_str()? {
                "press" if v["button"].is_null() || v["button"] == "left" => vec![MouseEventKind::Down(MouseButton::Left)],
                "wheel" => {
                    let notches = |name: &str, less, more| {
                        let n = v[name].as_f64().unwrap_or(0.0).round().clamp(-NOTCHES, NOTCHES);
                        vec![if n < 0.0 { less } else { more }; n.abs() as usize]
                    };
                    [notches("dy", MouseEventKind::ScrollUp, MouseEventKind::ScrollDown),
                     notches("dx", MouseEventKind::ScrollLeft, MouseEventKind::ScrollRight)].concat()
                }
                _ => return None,
            };
            Some(Said::Events(kinds.into_iter().map(|kind| Event::Mouse(MouseEvent { kind, column, row, modifiers })).collect()))
        }
        kind @ ("select" | "open") => Some(Said::Go(v["id"].as_str()?.to_string(), kind == "open")),
        "cards" => Some(Said::Asks(About::Cards)),
        "detail" => Some(Said::Asks(About::Detail)),
        "end" => Some(Said::End),
        _ => None,
    }
}

/// The keys of a "key" line: the one it names, else the characters of its text. An input method gives several at once.
fn keys(v: &Value, modifiers: KeyModifiers) -> Option<Vec<KeyCode>> {
    let shift = modifiers.contains(KeyModifiers::SHIFT);
    if let Some(name) = v["name"].as_str() {
        return Some(vec![match name {
            "enter" => KeyCode::Enter,
            "esc" => KeyCode::Esc,
            "tab" if shift => KeyCode::BackTab,
            "tab" => KeyCode::Tab,
            "backspace" => KeyCode::Backspace,
            "delete" => KeyCode::Delete,
            "up" => KeyCode::Up,
            "down" => KeyCode::Down,
            "left" => KeyCode::Left,
            "right" => KeyCode::Right,
            "home" => KeyCode::Home,
            "end" => KeyCode::End,
            "pageup" => KeyCode::PageUp,
            "pagedown" => KeyCode::PageDown,
            "space" => KeyCode::Char(' '),
            _ => return None,
        }]);
    }
    // Shift and y is no y, whichever way it is said
    let typed = |c: char| KeyCode::Char(if shift { c.to_ascii_uppercase() } else { c });
    Some(v["text"].as_str()?.chars().filter(|c| !c.is_control()).map(typed).collect())
}

/// Reads stdin to its end on a thread. The end stops what main may be waiting for, so that it gets there at once.
fn listen(say: Sender<Said>) {
    thread::spawn(move || {
        let (mut stdin, mut line) = (io::stdin().lock(), vec![]);
        loop {
            line.clear();
            let said = match stdin.read_until(b'\n', &mut line) {
                Ok(n) if n > 0 => read_line(&line),
                _ => Some(Said::End),
            };
            let end = matches!(said, Some(Said::End));
            if said.is_some_and(|s| say.send(s).is_err()) || end {
                return children::stop();
            }
        }
    });
}

enum Step {
    Size(u16, u16),
    Event(Event),
    Go(String, bool),
}

/// What App is told to do.
enum Told {
    Event(Event),
    Go(String, bool),
}

struct Input {
    said: Receiver<Said>,
    steps: VecDeque<Step>, // in the order they were said: a click before a new size is one on the old screen
    size: Option<(u16, u16)>,
    asked: Vec<About>, // not answered yet
    ended: bool,
    written: u64, // the number of the newest screen that is on stdout
}

impl Input {
    fn new(said: Receiver<Said>) -> Input {
        Input { said, steps: VecDeque::new(), size: None, asked: vec![], ended: false, written: 0 }
    }

    fn hear(&mut self, said: Said) {
        match said {
            Said::Size(cols, rows) => self.steps.push_back(Step::Size(cols, rows)),
            Said::Events(events) => self.steps.extend(events.into_iter().map(Step::Event)),
            Said::Go(id, open) => self.steps.push_back(Step::Go(id, open)),
            Said::Asks(about) => self.asked.push(about),
            Said::End => self.ended = true,
            Said::Written(number) => self.written = number,
        }
    }

    /// Everything said so far.
    fn catch_up(&mut self) {
        while let Ok(said) = self.said.try_recv() {
            self.hear(said);
        }
    }

    /// The next thing said, whatever it is, but not longer than `wait`. Nothing after the end.
    fn listen(&mut self, wait: Duration) {
        if self.ended {
            return;
        }
        match self.said.recv_timeout(wait) {
            Ok(said) => self.hear(said),
            Err(RecvTimeoutError::Timeout) => {}
            Err(RecvTimeoutError::Disconnected) => self.ended = true,
        }
        self.catch_up();
    }

    /// The next key, click, paste or card to go to. None: a new size, a question of the other program, a screen that
    /// was written, the end, or nothing for as long as `wait`.
    fn step(&mut self, wait: Duration) -> Option<Told> {
        self.catch_up();
        if self.steps.is_empty() && self.asked.is_empty() {
            self.listen(wait);
        }
        if self.ended {
            return None; // what was typed just before it is not acted on
        }
        match self.steps.pop_front()? {
            Step::Size(cols, rows) => {
                self.size = Some((cols, rows));
                None
            }
            Step::Event(e) => Some(Told::Event(e)),
            Step::Go(id, open) => Some(Told::Go(id, open)),
        }
    }

    /// Leaves out the keys, clicks and pastes said so far. A new size counts.
    fn forget(&mut self) {
        self.catch_up();
        for step in self.steps.drain(..) {
            if let Step::Size(cols, rows) = step {
                self.size = Some((cols, rows));
            }
        }
    }

    /// Whether the screen of this number is on stdout, waited for as long as `wait` or until something is said. What is
    /// typed, clicked and pasted up to then was for an older screen, and is left out.
    fn sees(&mut self, number: u64, wait: Duration) -> bool {
        self.forget();
        if self.written < number {
            self.listen(wait);
            self.forget();
        }
        self.written >= number
    }
}

impl Events for Input {
    fn waiting(&mut self) -> io::Result<bool> {
        self.catch_up();
        Ok(self.steps.iter().any(|s| matches!(s, Step::Event(_))))
    }

    fn next(&mut self) -> io::Result<Event> {
        while let Some(step) = self.steps.pop_front() {
            match step {
                Step::Size(cols, rows) => self.size = Some((cols, rows)),
                Step::Event(e) => return Ok(e),
                Step::Go(..) => {} // for a screen without the question that App asks now
            }
        }
        Err(io::ErrorKind::UnexpectedEof.into())
    }
}

// ---------- out: the screens ----------

enum Line {
    Frame(u64, String),
    Other(String),
}

/// Writes stdout on a thread of its own: a program that stops reading does not keep task-rs from ending.
struct Output {
    lines: Sender<Line>,
    closed: Receiver<()>, // after the last line
    newest: (u64, String), // the last screen sent to be written, and its number, from 1
}

impl Output {
    /// `say`: told which screen was written, and the end when nobody reads stdout any more.
    fn new(say: Sender<Said>) -> Output {
        let (lines, next) = mpsc::channel::<Line>();
        let (done, closed) = mpsc::channel();
        thread::spawn(move || {
            let _done: Sender<()> = done;
            let (mut shown, mut after) = (String::new(), None);
            while let Some(mut line) = after.take().or_else(|| next.recv().ok()) {
                // only the newest screen, when several were drawn while the last one was being written. The next line is
                // taken only while this one is a screen: behind another line, it would be lost
                while let Line::Frame(..) = &line {
                    let Ok(newer) = next.try_recv() else { break };
                    if let Line::Other(_) = newer {
                        after = Some(newer);
                        break;
                    }
                    line = newer;
                }
                let (number, text) = match line {
                    Line::Frame(number, text) if text == shown => (Some(number), None),
                    Line::Frame(number, text) => {
                        shown = text;
                        (Some(number), Some(&shown))
                    }
                    Line::Other(ref text) => (None, Some(text)),
                };
                if let Some(text) = text {
                    let mut stdout = io::stdout().lock();
                    if stdout.write_all(format!("{text}\n").as_bytes()).and_then(|_| stdout.flush()).is_err() {
                        let _ = say.send(Said::End);
                        return;
                    }
                }
                if let Some(number) = number {
                    let _ = say.send(Said::Written(number));
                }
            }
        });
        Output { lines, closed, newest: (0, String::new()) }
    }

    /// Has a screen written, and gives its number. The same one again is not sent, and keeps its number.
    fn frame(&mut self, text: String) -> u64 {
        if self.newest.1 != text {
            self.newest = (self.newest.0 + 1, text.clone());
            let _ = self.lines.send(Line::Frame(self.newest.0, text));
        }
        self.newest.0
    }

    fn say(&self, v: Value) {
        let _ = self.lines.send(Line::Other(v.to_string()));
    }

    /// The last line, waited for.
    fn end(self, v: Value) {
        self.say(v);
        drop(self.lines);
        let _ = self.closed.recv_timeout(LAST_WORDS);
    }
}

fn color(of: Color) -> Option<String> {
    const NAMES: [&str; 16] = ["black", "red", "green", "yellow", "blue", "magenta", "cyan", "white", "bright_black",
                               "bright_red", "bright_green", "bright_yellow", "bright_blue", "bright_magenta",
                               "bright_cyan", "bright_white"];
    let rgb = |r: u8, g: u8, b: u8| format!("#{r:02x}{g:02x}{b:02x}");
    // by its number in the terminal's palette, as ratatui sends it
    let n = match of {
        Color::Reset => return None,
        Color::Rgb(r, g, b) => return Some(rgb(r, g, b)),
        Color::Black => 0,
        Color::Red => 1,
        Color::Green => 2,
        Color::Yellow => 3,
        Color::Blue => 4,
        Color::Magenta => 5,
        Color::Cyan => 6,
        Color::Gray => 7,
        Color::DarkGray => 8,
        Color::LightRed => 9,
        Color::LightGreen => 10,
        Color::LightYellow => 11,
        Color::LightBlue => 12,
        Color::LightMagenta => 13,
        Color::LightCyan => 14,
        Color::White => 15,
        Color::Indexed(n) => n,
    };
    Some(match n {
        0..=15 => NAMES[n as usize].into(),
        16..=231 => {
            let level = |i: u8| if i == 0 { 0 } else { 55 + 40 * i };
            rgb(level((n - 16) / 36), level((n - 16) / 6 % 6), level((n - 16) % 6))
        }
        _ => rgb(8 + 10 * (n - 232), 8 + 10 * (n - 232), 8 + 10 * (n - 232)),
    })
}

/// How a cell looks, as the fields a span has next to its text: none for plain text.
fn look(cell: &Cell) -> Map<String, Value> {
    let mut look = Map::new();
    for (name, of) in [("fg", cell.fg), ("bg", cell.bg)] {
        if let Some(of) = color(of) {
            look.insert(name.into(), of.into());
        }
    }
    for (name, of) in [("bold", Modifier::BOLD), ("dim", Modifier::DIM), ("italic", Modifier::ITALIC),
                       ("underline", Modifier::UNDERLINED), ("strikethrough", Modifier::CROSSED_OUT),
                       ("reverse", Modifier::REVERSED)] {
        if cell.modifier.contains(of) {
            look.insert(name.into(), true.into());
        }
    }
    look
}

/// A row's spans: its text, cut where the look changes. Plain spaces at its end are left out.
fn spans(buf: &Buffer, y: u16) -> Vec<Value> {
    let mut spans: Vec<(String, Map<String, Value>)> = vec![];
    let (mut x, mut last) = (0, None::<&Cell>);
    while x < buf.area.width {
        let cell = &buf[(x, y)];
        let same = last.is_some_and(|l| (l.fg, l.bg, l.modifier) == (cell.fg, cell.bg, cell.modifier));
        match spans.last_mut().filter(|_| same) {
            Some((text, _)) => text.push_str(cell.symbol()),
            None => spans.push((cell.symbol().to_string(), look(cell))),
        }
        last = Some(cell);
        x += cell.cell_width().max(1); // a terminal shows nothing of the cell under a wide character's second half
    }
    if let Some((text, _)) = spans.last_mut().filter(|(_, look)| look.is_empty()) {
        text.truncate(text.trim_end_matches(' ').len());
    }
    spans.into_iter().filter(|(text, _)| !text.is_empty()).map(|(text, mut span)| {
        span.insert("text".into(), text.into());
        Value::Object(span)
    }).collect()
}

/// What a screen is of, for a program that does not read its text: the card the keys act on, whether it is open, what
/// has the keys instead (the comment box, a question), and the action under way.
fn state(app: &App) -> Map<String, Value> {
    let mut state = Map::new();
    let mut tell = |name: &str, of: Option<Value>| of.map(|of| state.insert(name.into(), of));
    tell("card", app.focused().map(|t| t.id.clone().into()));
    tell("open", app.reader.as_ref().map(|_| true.into()));
    tell("busy", if app.ask.is_some() { Some("question".into()) } else { app.writing.then(|| "writing".into()) });
    tell("running", app.running.as_ref().map(|run| run.action.command(&run.id).into()));
    state
}

/// The cards on the board, in its order, and why it could not be read.
fn cards(app: &App) -> Value {
    let cards: Vec<Value> = app.board.iter().map(|t| {
        json!({"id": t.id, "title": t.title, "status": shown_status(t), "repo": t.repo, "agent": t.agent,
               "waits_for": t.waits_for, "review": t.review})
    }).collect();
    with_error(json!({"type": "cards", "cards": cards}), &app.error)
}

/// The open card's Goal and latest report, as far as they were read; without an id when no card is open.
fn detail(app: &App) -> Value {
    let Some(r) = &app.reader else { return json!({"type": "detail"}) };
    let read = r.comments.as_ref();
    let comments = read.and_then(|c| report::comments_from(&c.saved, &r.decide.issues, r.task.num));
    let latest = comments.as_ref().and_then(|c| c.latest_report()).map(|c| &c.body);
    let v = json!({"type": "detail", "id": r.task.id, "goal": r.task.body, "report": latest,
                   "loading": read.is_some_and(|c| c.reading.is_some())});
    with_error(v, read.map_or("", |c| &c.error))
}

fn with_error(mut v: Value, error: &str) -> Value {
    if !error.is_empty() {
        v["error"] = error.into();
    }
    v
}

fn frame(buf: &Buffer, cursor: Option<Position>, state: Map<String, Value>) -> String {
    let lines: Vec<Vec<Value>> = (0..buf.area.height).map(|y| spans(buf, y)).collect();
    let mut frame = json!({"type": "frame", "cols": buf.area.width, "rows": buf.area.height, "lines": lines});
    if let Some(at) = cursor {
        frame["cursor"] = json!({"x": at.x, "y": at.y});
    }
    if let Value::Object(fields) = &mut frame {
        fields.extend(state);
    }
    frame.to_string()
}

/// The app's screen, drawn into memory at this size.
pub(super) fn draw(app: &mut App, screen: &mut Terminal<TestBackend>, (cols, rows): (u16, u16)) -> String {
    if screen.backend().buffer().area.as_size() != (cols, rows).into() {
        screen.backend_mut().resize(cols, rows);
    }
    let Ok(drawn) = screen.draw(|f| app.draw(f)); // memory does not fail
    let buf = drawn.buffer.clone();
    let cursor = screen.backend();
    let cursor = cursor.cursor_visible().then(|| cursor.cursor_position());
    frame(&buf, cursor, state(app))
}

// ---------- the loop ----------

/// main_loop without a terminal, from the first size to the end.
fn serve(input: &mut Input, output: &mut Output) {
    while input.size.is_none() && !input.ended {
        input.step(Duration::MAX); // a key for a screen nobody has seen yet does nothing
    }
    let Some(size) = input.size.filter(|_| !input.ended) else { return };
    let mut app = App::new();
    let Ok(mut screen) = Terminal::new(TestBackend::new(size.0, size.1));
    let mut asked = None; // how the last screen has the question: not at all, cut off (false) or whole (true)
    let mut unseen = None; // the first screen that has it so, until that one (or a newer one) is on stdout
    while !app.quit && !input.ended {
        for about in std::mem::take(&mut input.asked) {
            output.say(match about {
                About::Cards => cards(&app),
                About::Detail => detail(&app),
            });
        }
        let number = output.frame(draw(&mut app, &mut screen, input.size.unwrap_or(size)));
        let asks = app.ask.as_ref().map(|ask| ask.fits);
        if asks != asked {
            (asked, unseen) = (asks, asks.map(|_| number));
        }
        // what came before the question was written is no answer to it, however long the other program did not read. The
        // quiet time starts then. A new size and the end count meanwhile
        if let (Some(first), Some(ask)) = (unseen, app.ask.as_mut()) {
            if input.sees(first, TICK) {
                ask.disturb(Instant::now());
                unseen = None;
            }
        } else {
            match input.step(TICK) {
                Some(Told::Event(event)) => {
                    let _ = app.take(event, input);
                    if app.confirm.take().is_some() {
                        app.warn(NO_LAZYGIT.into());
                    }
                }
                Some(Told::Go(id, open)) => app.go(&id, open),
                None => {}
            }
        }
        if !input.ended {
            app.tick();
        }
    }
    // as `q`, not before the action under way has ended. Nothing new starts meanwhile, and gh is not waited for
    children::stop();
    if let Some(run) = &app.running {
        let _ = run.done.recv();
    }
}

pub(super) fn run() {
    let (say, said) = mpsc::channel();
    let mut output = Output::new(say.clone());
    output.say(json!({"type": "hello", "version": VERSION, "task_rs": crate::VERSION}));
    if let Err(e) = crate::try_board_config() {
        output.end(json!({"type": "end", "error": e, "help": crate::BOARD_HELP}));
        std::process::exit(1);
    }
    children::keep();
    listen(say);
    serve(&mut Input::new(said), &mut output);
    children::stop();
    output.end(json!({"type": "end"}));
}

#[cfg(test)]
mod tests {
    use super::*;
    use ratatui::style::{Style, Stylize};
    use ratatui::text::{Line, Span};
    use ratatui::layout::Rect;

    fn events(line: &str) -> Vec<Event> {
        match read_line(line.as_bytes()) {
            Some(Said::Events(events)) => events,
            _ => panic!("no events: {line}"),
        }
    }

    fn codes(line: &str) -> Vec<KeyCode> {
        events(line).into_iter().map(|e| match e {
            Event::Key(k) => k.code,
            e => panic!("no key: {e:?}"),
        }).collect()
    }

    #[test]
    fn a_key_is_named_or_the_text_it_types() {
        assert_eq!(codes(r#"{"type":"key","name":"end"}"#), [KeyCode::End]);
        assert_eq!(codes(r#"{"type":"key","text":"end"}"#), ['e', 'n', 'd'].map(KeyCode::Char));
        assert_eq!(codes(r#"{"type":"key","text":"差し"}"#), ['差', 'し'].map(KeyCode::Char));
        assert_eq!(codes(r#"{"type":"key","text":"y","shift":true}"#), [KeyCode::Char('Y')]);
        assert_eq!(codes(r#"{"type":"key","name":"tab","shift":true}"#), [KeyCode::BackTab]);
        assert_eq!(codes(r#"{"type":"key","text":"\ny\u001b"}"#), [KeyCode::Char('y')]); // no text, and no key either
        assert_eq!(events(r#"{"type":"key","text":"s","ctrl":true}"#),
                   [Event::Key(KeyEvent::new(KeyCode::Char('s'), KeyModifiers::CONTROL))]);
        assert_eq!(events(r#"{"type":"paste","text":"\ny\n"}"#), [Event::Paste("\ny\n".into())]);
    }

    #[test]
    fn the_wheel_turns_by_notches_and_a_huge_turn_is_cut() {
        let kinds = |line: &str| events(line).into_iter().map(|e| match e {
            Event::Mouse(m) => (m.kind, m.column, m.row),
            e => panic!("no mouse: {e:?}"),
        }).collect::<Vec<_>>();
        assert_eq!(kinds(r#"{"type":"mouse","action":"wheel","x":3,"y":4.0,"dy":-2}"#), [(MouseEventKind::ScrollUp, 3, 4); 2]);
        assert_eq!(kinds(r#"{"type":"mouse","action":"wheel","x":3,"y":4,"dx":1}"#), [(MouseEventKind::ScrollRight, 3, 4)]);
        assert_eq!(kinds(r#"{"type":"mouse","action":"wheel","x":3,"y":4,"dy":1e300}"#).len(), 50);
        assert_eq!(kinds(r#"{"type":"mouse","action":"press","x":3,"y":4}"#), [(MouseEventKind::Down(MouseButton::Left), 3, 4)]);
    }

    #[test]
    fn what_came_before_the_question_is_forgotten_but_for_the_size() {
        let (say, said) = mpsc::channel();
        let mut input = Input::new(said);
        for line in [r#"{"type":"key","text":"y"}"#, r#"{"type":"size","cols":9,"rows":3}"#, r#"{"type":"paste","text":"y"}"#] {
            say.send(read_line(line.as_bytes()).unwrap()).unwrap();
        }
        assert!(input.waiting().unwrap());
        input.forget();
        assert!(!input.waiting().unwrap());
        assert_eq!(input.size, Some((9, 3)));
        // and what came just before the end is not acted on
        say.send(read_line(br#"{"type":"key","text":"y"}"#).unwrap()).unwrap();
        say.send(Said::End).unwrap();
        assert!(input.step(TICK).is_none() && input.ended);
    }

    #[test]
    fn a_screen_is_seen_once_it_was_written_and_what_was_typed_before_is_left_out() {
        let (say, said) = mpsc::channel();
        let mut input = Input::new(said);
        let y = || read_line(br#"{"type":"key","text":"y"}"#).unwrap();
        say.send(Said::Written(1)).unwrap();
        say.send(y()).unwrap();
        assert!(!input.sees(2, Duration::ZERO) && !input.waiting().unwrap());
        say.send(y()).unwrap();
        say.send(Said::Written(3)).unwrap(); // 2 was left out for a newer one
        assert!(input.sees(2, Duration::MAX) && !input.waiting().unwrap());
        say.send(y()).unwrap();
        assert!(input.step(TICK).is_some());
        say.send(Said::End).unwrap(); // and nobody waits for a screen after the end
        assert!(!input.sees(4, Duration::MAX) && input.ended);
        assert!(!input.sees(4, Duration::MAX));
    }

    #[test]
    fn a_question_is_kept_for_its_answer_and_a_card_to_go_to_only_while_its_screen_is_there() {
        let (say, said) = mpsc::channel();
        let mut input = Input::new(said);
        for line in [r#"{"type":"open","id":"5"}"#, r#"{"type":"cards"}"#, r#"{"type":"detail"}"#] {
            say.send(read_line(line.as_bytes()).unwrap()).unwrap();
        }
        assert!(!input.waiting().unwrap()); // no key, so no paste either
        input.forget();
        assert!(input.steps.is_empty() && matches!(input.asked[..], [About::Cards, About::Detail]));
        say.send(read_line(br#"{"type":"select","id":"5"}"#).unwrap()).unwrap();
        assert!(matches!(input.step(TICK), Some(Told::Go(id, false)) if id == "5"));
        assert!(input.step(Duration::MAX).is_none()); // the answers do not wait for something else to happen
        assert!(read_line(br#"{"type":"open","id":5}"#).is_none());
    }

    #[test]
    fn a_row_is_cut_where_its_look_changes_and_ends_with_its_last_character() {
        let mut buf = Buffer::empty(Rect::new(0, 0, 20, 2));
        buf.set_line(0, 0, &Line::from(vec!["日本".red(), "語 ".red(), Span::raw("a"), "b".bold().italic(),
                                            Span::styled("c", Style::new().fg(Color::Indexed(208)).bg(Color::DarkGray))]), 20);
        assert_eq!(serde_json::to_value(spans(&buf, 0)).unwrap(), json!([
            {"text": "日本語 ", "fg": "red"}, {"text": "a"}, {"text": "b", "bold": true, "italic": true},
            {"text": "c", "fg": "#ff8700", "bg": "bright_black"}]));
        assert!(spans(&buf, 1).is_empty());
        buf.set_style(Rect::new(18, 1, 2, 1), Style::new().reversed()); // spaces that are seen
        assert_eq!(serde_json::to_value(spans(&buf, 1)).unwrap(),
                   json!([{"text": " ".repeat(18)}, {"text": "  ", "reverse": true}]));
    }
}
