//! The decision view's comment box: a multi-line text input. GPUI has no ready-made one; this is gpui 0.2.2's own
//! `examples/input.rs` (one line, no wrap) adapted:
//!   - many lines: Enter inserts a newline, the text wraps at the box's width, and up / down / home / end move by line
//!   - the box grows with its text (`request_measured_layout`), up to the height the caller gives it
//!   - IME (fcitx5, ibus...): `EntityInputHandler` gives the platform the marked (pre-edit) text and the caret's
//!     bounds, and every caret move calls `invalidate_character_coordinates`, so the candidate window opens at the
//!     caret, on any line
//!   - the example's `replace_and_mark_text_in_range` mixed up the pre-edit's own offsets with the whole text's;
//!     fixed here (`marked_selection`)
//!
//! Keys: the box's key context is "CommentBox". The board's bindings are bound in "Board && !CommentBox", so while
//! the box has focus j, k, q... are typed into it; Escape (`LeaveBox`, handled by the Board) leaves it.

use gpui::{
    actions, div, fill, point, prelude::*, px, relative, rgb, rgba, size, App, AvailableSpace, Bounds, ClipboardItem,
    Context, CursorStyle, ElementId, ElementInputHandler, Entity, EntityInputHandler, FocusHandle, GlobalElementId,
    KeyBinding, LayoutId, MouseButton, MouseDownEvent, MouseMoveEvent, MouseUpEvent, PaintQuad, Pixels, Point,
    SharedString, Style, TextAlign, TextRun, UTF16Selection, UnderlineStyle, Window, WrappedLine,
};
use std::ops::Range;
use unicode_segmentation::UnicodeSegmentation;

actions!(comment_box, [Backspace, Delete, Left, Right, Up, Down, SelectLeft, SelectRight, SelectUp, SelectDown,
    SelectAll, Home, End, Newline, Paste, Cut, Copy]);

pub const CONTEXT: &str = "CommentBox";

/// The box is never shorter than this many lines, so it reads as a place to write.
const MIN_ROWS: usize = 3;

pub fn keymap() -> Vec<KeyBinding> {
    let c = Some(CONTEXT);
    vec![
        KeyBinding::new("backspace", Backspace, c),
        KeyBinding::new("delete", Delete, c),
        KeyBinding::new("left", Left, c),
        KeyBinding::new("right", Right, c),
        KeyBinding::new("up", Up, c),
        KeyBinding::new("down", Down, c),
        KeyBinding::new("shift-left", SelectLeft, c),
        KeyBinding::new("shift-right", SelectRight, c),
        KeyBinding::new("shift-up", SelectUp, c),
        KeyBinding::new("shift-down", SelectDown, c),
        KeyBinding::new("secondary-a", SelectAll, c),
        KeyBinding::new("home", Home, c),
        KeyBinding::new("end", End, c),
        KeyBinding::new("enter", Newline, c),
        KeyBinding::new("shift-enter", Newline, c),
        KeyBinding::new("secondary-v", Paste, c),
        KeyBinding::new("secondary-c", Copy, c),
        KeyBinding::new("secondary-x", Cut, c),
    ]
}

/// What the last paint laid out: each hard line (`\n`-separated) as one wrapped line, with where it starts in the
/// text and how far down it is drawn.
struct Layout {
    lines: Vec<(usize, WrappedLine, Pixels)>,
    bounds: Bounds<Pixels>,
    line_height: Pixels,
}

impl Layout {
    /// The caret's top-left for a byte offset, relative to the box's origin.
    fn position(&self, offset: usize) -> Point<Pixels> {
        for (start, line, y) in &self.lines {
            if offset <= start + line.len() {
                let p = line.position_for_index(offset - start, self.line_height).unwrap_or_default();
                return point(p.x, p.y + *y);
            }
        }
        point(px(0.), px(0.))
    }

    /// The byte offset nearest to a point relative to the box's origin.
    fn offset(&self, p: Point<Pixels>) -> usize {
        let Some(last) = self.lines.last() else { return 0 };
        let (start, line, y) = self.lines.iter()
            .find(|(_, l, y)| p.y < *y + l.size(self.line_height).height)
            .unwrap_or(last);
        if p.y < px(0.) {
            return 0;
        }
        let local = point(p.x.max(px(0.)), (p.y - *y).max(px(0.)));
        start + match line.closest_index_for_position(local, self.line_height) {
            Ok(i) | Err(i) => i.min(line.len()),
        }
    }

    fn height(&self) -> Pixels {
        self.lines.last().map_or(px(0.), |(_, l, y)| *y + l.size(self.line_height).height)
    }
}

pub struct CommentBox {
    pub focus_handle: FocusHandle,
    content: String,
    placeholder: SharedString,
    selected_range: Range<usize>,
    selection_reversed: bool,
    marked_range: Option<Range<usize>>,
    layout: Option<Layout>,
    is_selecting: bool,
}

impl CommentBox {
    pub fn new(placeholder: &str, cx: &mut Context<Self>) -> Self {
        CommentBox {
            focus_handle: cx.focus_handle(),
            content: String::new(),
            placeholder: placeholder.to_string().into(),
            selected_range: 0..0,
            selection_reversed: false,
            marked_range: None,
            layout: None,
            is_selecting: false,
        }
    }

    pub fn text(&self) -> &str {
        &self.content
    }

    /// The grey text shown while the box is empty: it says what the box's text is for on this card.
    pub fn set_placeholder(&mut self, placeholder: &str, cx: &mut Context<Self>) {
        if self.placeholder.as_ref() != placeholder {
            self.placeholder = placeholder.to_string().into();
            cx.notify();
        }
    }

    pub fn clear(&mut self, cx: &mut Context<Self>) {
        self.content.clear();
        self.selected_range = 0..0;
        self.selection_reversed = false;
        self.marked_range = None;
        cx.notify();
    }

    fn cursor_offset(&self) -> usize {
        if self.selection_reversed { self.selected_range.start } else { self.selected_range.end }
    }

    fn move_to(&mut self, offset: usize, window: &mut Window, cx: &mut Context<Self>) {
        self.selected_range = offset..offset;
        self.selection_reversed = false;
        window.invalidate_character_coordinates(); // the IME's candidate window follows the caret
        cx.notify()
    }

    fn select_to(&mut self, offset: usize, window: &mut Window, cx: &mut Context<Self>) {
        if self.selection_reversed {
            self.selected_range.start = offset
        } else {
            self.selected_range.end = offset
        };
        if self.selected_range.end < self.selected_range.start {
            self.selection_reversed = !self.selection_reversed;
            self.selected_range = self.selected_range.end..self.selected_range.start;
        }
        window.invalidate_character_coordinates();
        cx.notify()
    }

    fn previous_boundary(&self, offset: usize) -> usize {
        previous_boundary(&self.content, offset)
    }

    fn next_boundary(&self, offset: usize) -> usize {
        next_boundary(&self.content, offset)
    }

    /// The offset one line up (-1) or down (1) from the caret, at the same x; the start or end past the first or
    /// last line.
    fn vertical(&self, dir: f32) -> usize {
        let Some(l) = self.layout.as_ref() else { return self.cursor_offset() };
        let p = l.position(self.cursor_offset());
        let y = p.y + l.line_height * (dir + 0.5);
        if y < px(0.) {
            0
        } else if y >= l.height() {
            self.content.len()
        } else {
            l.offset(point(p.x, y))
        }
    }

    fn left(&mut self, _: &Left, window: &mut Window, cx: &mut Context<Self>) {
        let to = if self.selected_range.is_empty() { self.previous_boundary(self.cursor_offset()) } else { self.selected_range.start };
        self.move_to(to, window, cx)
    }

    fn right(&mut self, _: &Right, window: &mut Window, cx: &mut Context<Self>) {
        let to = if self.selected_range.is_empty() { self.next_boundary(self.selected_range.end) } else { self.selected_range.end };
        self.move_to(to, window, cx)
    }

    fn up(&mut self, _: &Up, window: &mut Window, cx: &mut Context<Self>) { let to = self.vertical(-1.); self.move_to(to, window, cx) }
    fn down(&mut self, _: &Down, window: &mut Window, cx: &mut Context<Self>) { let to = self.vertical(1.); self.move_to(to, window, cx) }

    fn select_left(&mut self, _: &SelectLeft, window: &mut Window, cx: &mut Context<Self>) {
        self.select_to(self.previous_boundary(self.cursor_offset()), window, cx);
    }

    fn select_right(&mut self, _: &SelectRight, window: &mut Window, cx: &mut Context<Self>) {
        self.select_to(self.next_boundary(self.cursor_offset()), window, cx);
    }

    fn select_up(&mut self, _: &SelectUp, window: &mut Window, cx: &mut Context<Self>) { let to = self.vertical(-1.); self.select_to(to, window, cx) }
    fn select_down(&mut self, _: &SelectDown, window: &mut Window, cx: &mut Context<Self>) { let to = self.vertical(1.); self.select_to(to, window, cx) }

    fn select_all(&mut self, _: &SelectAll, window: &mut Window, cx: &mut Context<Self>) {
        self.move_to(0, window, cx);
        self.select_to(self.content.len(), window, cx)
    }

    fn home(&mut self, _: &Home, window: &mut Window, cx: &mut Context<Self>) {
        self.move_to(line_start(&self.content, self.cursor_offset()), window, cx);
    }

    fn end(&mut self, _: &End, window: &mut Window, cx: &mut Context<Self>) {
        self.move_to(line_end(&self.content, self.cursor_offset()), window, cx);
    }

    fn newline(&mut self, _: &Newline, window: &mut Window, cx: &mut Context<Self>) {
        self.replace_text_in_range(None, "\n", window, cx)
    }

    fn backspace(&mut self, _: &Backspace, window: &mut Window, cx: &mut Context<Self>) {
        if self.selected_range.is_empty() {
            self.select_to(self.previous_boundary(self.cursor_offset()), window, cx)
        }
        self.replace_text_in_range(None, "", window, cx)
    }

    fn delete(&mut self, _: &Delete, window: &mut Window, cx: &mut Context<Self>) {
        if self.selected_range.is_empty() {
            self.select_to(self.next_boundary(self.cursor_offset()), window, cx)
        }
        self.replace_text_in_range(None, "", window, cx)
    }

    fn paste(&mut self, _: &Paste, window: &mut Window, cx: &mut Context<Self>) {
        if let Some(text) = cx.read_from_clipboard().and_then(|item| item.text()) {
            self.replace_text_in_range(None, &text.replace("\r\n", "\n"), window, cx); // newlines kept: many lines
        }
    }

    fn copy(&mut self, _: &Copy, _: &mut Window, cx: &mut Context<Self>) {
        if !self.selected_range.is_empty() {
            cx.write_to_clipboard(ClipboardItem::new_string(self.content[self.selected_range.clone()].to_string()));
        }
    }

    fn cut(&mut self, _: &Cut, window: &mut Window, cx: &mut Context<Self>) {
        if !self.selected_range.is_empty() {
            cx.write_to_clipboard(ClipboardItem::new_string(self.content[self.selected_range.clone()].to_string()));
            self.replace_text_in_range(None, "", window, cx)
        }
    }

    fn offset_for_mouse(&self, position: Point<Pixels>) -> usize {
        match self.layout.as_ref() {
            Some(l) if !self.content.is_empty() => l.offset(position - l.bounds.origin),
            _ => 0,
        }
    }

    fn on_mouse_down(&mut self, event: &MouseDownEvent, window: &mut Window, cx: &mut Context<Self>) {
        window.focus(&self.focus_handle);
        self.is_selecting = true;
        let at = self.offset_for_mouse(event.position);
        if event.modifiers.shift { self.select_to(at, window, cx) } else { self.move_to(at, window, cx) }
    }

    fn on_mouse_up(&mut self, _: &MouseUpEvent, _: &mut Window, _: &mut Context<Self>) {
        self.is_selecting = false;
    }

    fn on_mouse_move(&mut self, event: &MouseMoveEvent, window: &mut Window, cx: &mut Context<Self>) {
        if self.is_selecting {
            self.select_to(self.offset_for_mouse(event.position), window, cx);
        }
    }
}

// ---------- plain text helpers (tested below without a window) ----------

fn offset_from_utf16(s: &str, utf16: usize) -> usize {
    let (mut utf8, mut count) = (0, 0);
    for ch in s.chars() {
        if count >= utf16 {
            break;
        }
        count += ch.len_utf16();
        utf8 += ch.len_utf8();
    }
    utf8
}

fn offset_to_utf16(s: &str, utf8: usize) -> usize {
    s[..utf8.min(s.len())].chars().map(char::len_utf16).sum()
}

fn previous_boundary(s: &str, offset: usize) -> usize {
    s.grapheme_indices(true).rev().find_map(|(i, _)| (i < offset).then_some(i)).unwrap_or(0)
}

fn next_boundary(s: &str, offset: usize) -> usize {
    s.grapheme_indices(true).find_map(|(i, _)| (i > offset).then_some(i)).unwrap_or(s.len())
}

fn line_start(s: &str, offset: usize) -> usize {
    s[..offset].rfind('\n').map_or(0, |i| i + 1)
}

fn line_end(s: &str, offset: usize) -> usize {
    s[offset..].find('\n').map_or(s.len(), |i| offset + i)
}

/// The selection after the IME replaced `range` with `new_text` and gave `selected_utf16`, which counts in UTF-16
/// inside `new_text` (the pre-edit), not in the whole text. None: the caret after the new text.
fn marked_selection(range: &Range<usize>, new_text: &str, selected_utf16: Option<&Range<usize>>) -> Range<usize> {
    match selected_utf16 {
        Some(r) => range.start + offset_from_utf16(new_text, r.start)..range.start + offset_from_utf16(new_text, r.end),
        None => range.start + new_text.len()..range.start + new_text.len(),
    }
}

impl EntityInputHandler for CommentBox {
    fn text_for_range(&mut self, range_utf16: Range<usize>, actual_range: &mut Option<Range<usize>>, _: &mut Window,
                      _: &mut Context<Self>) -> Option<String> {
        let range = offset_from_utf16(&self.content, range_utf16.start)..offset_from_utf16(&self.content, range_utf16.end);
        actual_range.replace(offset_to_utf16(&self.content, range.start)..offset_to_utf16(&self.content, range.end));
        Some(self.content[range].to_string())
    }

    fn selected_text_range(&mut self, _: bool, _: &mut Window, _: &mut Context<Self>) -> Option<UTF16Selection> {
        Some(UTF16Selection {
            range: offset_to_utf16(&self.content, self.selected_range.start)..offset_to_utf16(&self.content, self.selected_range.end),
            reversed: self.selection_reversed,
        })
    }

    fn marked_text_range(&self, _: &mut Window, _: &mut Context<Self>) -> Option<Range<usize>> {
        self.marked_range.as_ref().map(|r| offset_to_utf16(&self.content, r.start)..offset_to_utf16(&self.content, r.end))
    }

    fn unmark_text(&mut self, _: &mut Window, _: &mut Context<Self>) {
        self.marked_range = None;
    }

    fn replace_text_in_range(&mut self, range_utf16: Option<Range<usize>>, new_text: &str, window: &mut Window,
                             cx: &mut Context<Self>) {
        let range = range_utf16.as_ref()
            .map(|r| offset_from_utf16(&self.content, r.start)..offset_from_utf16(&self.content, r.end))
            .or(self.marked_range.clone())
            .unwrap_or(self.selected_range.clone());
        self.content.replace_range(range.clone(), new_text);
        self.selected_range = range.start + new_text.len()..range.start + new_text.len();
        self.selection_reversed = false;
        self.marked_range = None;
        window.invalidate_character_coordinates();
        cx.notify();
    }

    fn replace_and_mark_text_in_range(&mut self, range_utf16: Option<Range<usize>>, new_text: &str,
                                      new_selected_range_utf16: Option<Range<usize>>, window: &mut Window,
                                      cx: &mut Context<Self>) {
        let range = range_utf16.as_ref()
            .map(|r| offset_from_utf16(&self.content, r.start)..offset_from_utf16(&self.content, r.end))
            .or(self.marked_range.clone())
            .unwrap_or(self.selected_range.clone());
        self.content.replace_range(range.clone(), new_text);
        self.marked_range = (!new_text.is_empty()).then(|| range.start..range.start + new_text.len());
        self.selected_range = marked_selection(&range, new_text, new_selected_range_utf16.as_ref());
        self.selection_reversed = false;
        window.invalidate_character_coordinates();
        cx.notify();
    }

    /// Where the IME puts its candidate window: the caret's rectangle, in window coordinates.
    fn bounds_for_range(&mut self, range_utf16: Range<usize>, bounds: Bounds<Pixels>, _: &mut Window,
                        _: &mut Context<Self>) -> Option<Bounds<Pixels>> {
        let l = self.layout.as_ref()?;
        let start = offset_from_utf16(&self.content, range_utf16.start);
        let end = offset_from_utf16(&self.content, range_utf16.end);
        let (a, b) = (l.position(start), l.position(end));
        let width = if a.y == b.y { (b.x - a.x).max(px(2.)) } else { px(2.) };
        Some(Bounds::new(bounds.origin + a, size(width, l.line_height)))
    }

    fn character_index_for_point(&mut self, p: Point<Pixels>, _: &mut Window, _: &mut Context<Self>) -> Option<usize> {
        let l = self.layout.as_ref()?;
        l.bounds.localize(&p)?;
        Some(offset_to_utf16(&self.content, l.offset(p - l.bounds.origin)))
    }
}

// ---------- the element: shapes, wraps and paints the text, the caret and the selection ----------

struct BoxElement {
    input: Entity<CommentBox>,
}

struct Prepaint {
    lines: Vec<(usize, WrappedLine, Pixels)>,
    line_height: Pixels,
    cursor: Option<PaintQuad>,
    selection: Vec<PaintQuad>,
}

impl IntoElement for BoxElement {
    type Element = Self;
    fn into_element(self) -> Self::Element {
        self
    }
}

/// The text (or the placeholder) as runs: one run, with the IME's pre-edit underlined.
fn runs(window: &Window, len: usize, color: gpui::Hsla, marked: Option<&Range<usize>>) -> Vec<TextRun> {
    let run = TextRun { len, font: window.text_style().font(), color, background_color: None, underline: None,
                        strikethrough: None };
    match marked {
        Some(m) => vec![
            TextRun { len: m.start, ..run.clone() },
            TextRun { len: m.end - m.start, underline: Some(UnderlineStyle { color: Some(color), thickness: px(1.), wavy: false }), ..run.clone() },
            TextRun { len: len - m.end, ..run },
        ].into_iter().filter(|r| r.len > 0).collect(),
        None => vec![run],
    }
}

fn shape(window: &Window, text: SharedString, runs: &[TextRun], width: Option<Pixels>) -> Vec<(usize, WrappedLine, Pixels)> {
    let font_size = window.text_style().font_size.to_pixels(window.rem_size());
    let line_height = window.line_height();
    let lines = window.text_system().shape_text(text, font_size, runs, width, None).unwrap_or_default();
    let (mut start, mut y) = (0, px(0.));
    lines.into_iter().map(|l| {
        let here = (start, l, y);
        start += here.1.len() + 1;
        y += here.1.size(line_height).height;
        here
    }).collect()
}

impl Element for BoxElement {
    type RequestLayoutState = ();
    type PrepaintState = Prepaint;

    fn id(&self) -> Option<ElementId> {
        None
    }

    fn source_location(&self) -> Option<&'static core::panic::Location<'static>> {
        None
    }

    fn request_layout(&mut self, _: Option<&GlobalElementId>, _: Option<&gpui::InspectorElementId>, window: &mut Window,
                      cx: &mut App) -> (LayoutId, ()) {
        let input = self.input.read(cx);
        let text: SharedString = if input.content.is_empty() { input.placeholder.clone() } else { input.content.clone().into() };
        let run = runs(window, text.len(), gpui::black(), None);
        let (font_size, line_height) = (window.text_style().font_size.to_pixels(window.rem_size()), window.line_height());
        let mut style = Style::default();
        style.size.width = relative(1.).into();
        // the height follows the wrapped text: measured once taffy knows the width
        let id = window.request_measured_layout(style, move |known, available, window, _| {
            let width = known.width.or(match available.width { AvailableSpace::Definite(w) => Some(w), _ => None });
            let lines = window.text_system().shape_text(text.clone(), font_size, &run, width, None).unwrap_or_default();
            let rows: usize = lines.iter().map(|l| l.wrap_boundaries().len() + 1).sum();
            size(width.unwrap_or(px(0.)), line_height * rows.max(MIN_ROWS) as f32)
        });
        (id, ())
    }

    fn prepaint(&mut self, _: Option<&GlobalElementId>, _: Option<&gpui::InspectorElementId>, bounds: Bounds<Pixels>,
                _: &mut (), window: &mut Window, cx: &mut App) -> Prepaint {
        let input = self.input.read(cx);
        let color = window.text_style().color;
        let line_height = window.line_height();
        let empty = input.content.is_empty();
        let (text, runs) = if empty {
            (input.placeholder.clone(), runs(window, input.placeholder.len(), rgba(0x7f849cff).into(), None))
        } else {
            (SharedString::from(input.content.clone()), runs(window, input.content.len(), color, input.marked_range.as_ref()))
        };
        let lines = shape(window, text, &runs, Some(bounds.size.width));
        let layout = Layout { lines: if empty { vec![] } else { lines.clone() }, bounds, line_height };
        let at = |offset: usize| bounds.origin + layout.position(offset);
        let sel = input.selected_range.clone();
        let (cursor, selection) = if sel.is_empty() {
            (Some(fill(Bounds::new(at(input.cursor_offset()), size(px(2.), line_height)), rgb(0x89b4fa))), vec![])
        } else {
            // one quad per visual row the selection crosses
            let (a, b) = (layout.position(sel.start), layout.position(sel.end));
            let color = rgba(0x89b4fa55);
            let row = |y: Pixels, x0: Pixels, x1: Pixels| fill(Bounds::from_corners(
                bounds.origin + point(x0, y), bounds.origin + point(x1.max(x0 + px(4.)), y + line_height)), color);
            let mut quads = vec![];
            if a.y == b.y {
                quads.push(row(a.y, a.x, b.x));
            } else {
                quads.push(row(a.y, a.x, bounds.size.width));
                let mut y = a.y + line_height;
                while y < b.y {
                    quads.push(row(y, px(0.), bounds.size.width));
                    y += line_height;
                }
                quads.push(row(b.y, px(0.), b.x));
            }
            (None, quads)
        };
        Prepaint { lines, line_height, cursor, selection }
    }

    fn paint(&mut self, _: Option<&GlobalElementId>, _: Option<&gpui::InspectorElementId>, bounds: Bounds<Pixels>,
             _: &mut (), prepaint: &mut Prepaint, window: &mut Window, cx: &mut App) {
        let focus = self.input.read(cx).focus_handle.clone();
        // while focused, this element is where the platform (and its IME) sends text
        window.handle_input(&focus, ElementInputHandler::new(bounds, self.input.clone()), cx);
        for q in prepaint.selection.drain(..) {
            window.paint_quad(q);
        }
        for (_, line, y) in &prepaint.lines {
            let _ = line.paint(bounds.origin + point(px(0.), *y), prepaint.line_height, TextAlign::Left, None, window, cx);
        }
        if focus.is_focused(window) && let Some(c) = prepaint.cursor.take() {
            window.paint_quad(c);
        }
        let empty = self.input.read(cx).content.is_empty();
        let lines = std::mem::take(&mut prepaint.lines);
        let line_height = prepaint.line_height;
        self.input.update(cx, |input, _| {
            input.layout = Some(Layout { lines: if empty { vec![] } else { lines }, bounds, line_height });
        });
    }
}

impl Render for CommentBox {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let focused = self.focus_handle.is_focused(window);
        div()
            .id("comment-box")
            .key_context(CONTEXT)
            .track_focus(&self.focus_handle)
            .cursor(CursorStyle::IBeam)
            .on_action(cx.listener(Self::backspace))
            .on_action(cx.listener(Self::delete))
            .on_action(cx.listener(Self::left))
            .on_action(cx.listener(Self::right))
            .on_action(cx.listener(Self::up))
            .on_action(cx.listener(Self::down))
            .on_action(cx.listener(Self::select_left))
            .on_action(cx.listener(Self::select_right))
            .on_action(cx.listener(Self::select_up))
            .on_action(cx.listener(Self::select_down))
            .on_action(cx.listener(Self::select_all))
            .on_action(cx.listener(Self::home))
            .on_action(cx.listener(Self::end))
            .on_action(cx.listener(Self::newline))
            .on_action(cx.listener(Self::paste))
            .on_action(cx.listener(Self::cut))
            .on_action(cx.listener(Self::copy))
            .on_mouse_down(MouseButton::Left, cx.listener(Self::on_mouse_down))
            .on_mouse_up(MouseButton::Left, cx.listener(Self::on_mouse_up))
            .on_mouse_up_out(MouseButton::Left, cx.listener(Self::on_mouse_up))
            .on_mouse_move(cx.listener(Self::on_mouse_move))
            .w_full()
            .max_h(px(220.))
            .overflow_y_scroll()
            .p_2()
            .rounded_md()
            .border_1()
            .border_color(rgb(if focused { 0x89b4fa } else { 0x313244 }))
            .bg(rgb(0x11111b))
            .child(BoxElement { input: cx.entity() })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn utf16_offsets_with_japanese_and_emoji() {
        let s = "aあ😀\nb";
        assert_eq!(offset_from_utf16(s, 0), 0);
        assert_eq!(offset_from_utf16(s, 1), 1); // after a
        assert_eq!(offset_from_utf16(s, 2), 4); // after あ (3 bytes, 1 unit)
        assert_eq!(offset_from_utf16(s, 4), 8); // after 😀 (4 bytes, 2 units)
        assert_eq!(offset_to_utf16(s, 8), 4);
        assert_eq!(offset_to_utf16(s, s.len()), 6);
    }

    #[test]
    fn grapheme_boundaries_do_not_split_characters() {
        let s = "あい";
        assert_eq!(next_boundary(s, 0), 3);
        assert_eq!(previous_boundary(s, 6), 3);
        assert_eq!(previous_boundary(s, 0), 0);
        assert_eq!(next_boundary(s, 6), 6);
    }

    #[test]
    fn home_and_end_stay_on_the_line() {
        let s = "one\nふたつ\nthree";
        assert_eq!(line_start(s, 7), 4);
        assert_eq!(line_end(s, 7), 13);
        assert_eq!(line_start(s, 2), 0);
        assert_eq!(line_end(s, 14), s.len());
    }

    #[test]
    fn ime_selection_counts_inside_the_pre_edit() {
        // "ab" + pre-edit "にほん" replacing 2..2, caret inside the pre-edit after に (UTF-16 1)
        let r = marked_selection(&(2..2), "にほん", Some(&(1..1)));
        assert_eq!(r, 5..5);
        // whole pre-edit selected
        assert_eq!(marked_selection(&(2..2), "にほん", Some(&(0..3))), 2..11);
        assert_eq!(marked_selection(&(2..4), "日本", None), 8..8);
    }
}
