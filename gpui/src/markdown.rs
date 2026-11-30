//! Markdown for Issue bodies: GitHub-flavored enough for task-hub's tickets (headings, lists, task lists, code,
//! quotes, tables, links). GPUI has no markdown element (Zed's lives in Zed and is not published), so this file is
//! two halves:
//!
//!   parse()  - pulldown-cmark events -> a small list of Blocks. Plain Rust, no GPUI: it runs on the background
//!              thread with the rest of data::load(), so the UI thread never parses.
//!   render() - Blocks -> GPUI elements. Each paragraph is ONE StyledText with highlight ranges (bold, code, links),
//!              so GPUI wraps mixed styles as one run of text; InteractiveText makes the link ranges clickable.

use gpui::{
    div, prelude::*, px, rgb, AnyElement, App, ElementId, FontStyle, FontWeight, HighlightStyle, Hsla,
    InteractiveText, SharedString, StrikethroughStyle, StyledText, UnderlineStyle, Window,
};
use pulldown_cmark::{CodeBlockKind, Event, HeadingLevel, Options, Parser, Tag, TagEnd};
use std::ops::Range;

// ---------- the parsed form ----------

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Mark {
    Bold,
    Italic,
    Code,
    Strike,
    Link,
}

/// One run of text with styled ranges. Ranges are byte offsets into `text`.
#[derive(Clone, Debug, Default)]
pub struct Inline {
    pub text: String,
    pub marks: Vec<(Range<usize>, Mark)>,
    pub links: Vec<(Range<usize>, String)>,
}

impl Inline {
    fn is_blank(&self) -> bool {
        self.text.trim().is_empty()
    }
}

#[derive(Clone, Debug, PartialEq)]
pub enum Marker {
    Bullet,
    Number(u64),
    Task(bool),
}

#[derive(Clone, Debug)]
pub enum Block {
    Heading(u8, Inline),
    Paragraph(Inline),
    Item { depth: usize, marker: Marker, body: Inline },
    Quote(Inline),
    Code { lang: String, text: String },
    Table { head: Vec<Inline>, rows: Vec<Vec<Inline>> },
    Rule,
}

// ---------- parse ----------

struct ListState {
    next: Option<u64>, // the next number, for an ordered list
}

#[derive(Default)]
struct Builder {
    blocks: Vec<Block>,
    inline: Option<Inline>,
    open: Vec<(Mark, usize, String)>, // marks started but not ended: kind, start offset, link url
    lists: Vec<ListState>,
    item: Option<(usize, Marker)>,    // the list item whose text is being collected
    quote: usize,
    heading: Option<u8>,
    code: Option<(String, String)>,
    table: Option<(Vec<Inline>, Vec<Vec<Inline>>, bool)>, // head, rows, in head
}

impl Builder {
    fn inline(&mut self) -> &mut Inline {
        self.inline.get_or_insert_with(Inline::default)
    }

    fn push_text(&mut self, t: &str) {
        self.inline().text.push_str(t);
    }

    /// The collected text becomes a block of the kind the current position says.
    fn flush(&mut self) {
        let Some(inline) = self.inline.take() else { return };
        if let Some((head, rows, in_head)) = &mut self.table {
            // a table cell: kept by the TableCell end, see below
            if *in_head { head.push(inline) } else if let Some(row) = rows.last_mut() { row.push(inline) }
            return;
        }
        if inline.is_blank() && self.item.is_none() {
            return;
        }
        let block = if let Some(level) = self.heading {
            Block::Heading(level, inline)
        } else if let Some((depth, marker)) = self.item.take() {
            Block::Item { depth, marker, body: inline }
        } else if self.quote > 0 {
            Block::Quote(inline)
        } else {
            Block::Paragraph(inline)
        };
        self.blocks.push(block);
    }

    fn start_mark(&mut self, mark: Mark, url: String) {
        let at = self.inline().text.len();
        self.open.push((mark, at, url));
    }

    fn end_mark(&mut self, mark: Mark) {
        if let Some(pos) = self.open.iter().rposition(|(m, _, _)| *m == mark) {
            let (_, start, url) = self.open.remove(pos);
            let end = self.inline().text.len();
            if end > start {
                let inline = self.inline();
                inline.marks.push((start..end, mark));
                if mark == Mark::Link {
                    inline.links.push((start..end, url));
                }
            }
        }
    }
}

pub fn parse(src: &str) -> Vec<Block> {
    let options = Options::ENABLE_TABLES | Options::ENABLE_TASKLISTS | Options::ENABLE_STRIKETHROUGH;
    let mut b = Builder::default();
    for event in Parser::new_ext(src, options) {
        match event {
            Event::Start(tag) => match tag {
                Tag::Paragraph => {
                    // a loose list item: a second paragraph in the same item continues it on a new line
                    if b.item.is_none() {
                        b.flush();
                    } else if b.inline.as_ref().map_or(false, |i| !i.is_blank()) {
                        b.push_text("\n");
                    }
                }
                Tag::Heading { level, .. } => {
                    b.flush();
                    b.heading = Some(match level {
                        HeadingLevel::H1 => 1,
                        HeadingLevel::H2 => 2,
                        HeadingLevel::H3 => 3,
                        _ => 4,
                    });
                }
                Tag::BlockQuote(_) => {
                    b.flush();
                    b.quote += 1;
                }
                Tag::CodeBlock(kind) => {
                    b.flush();
                    let lang = match kind {
                        CodeBlockKind::Fenced(l) => l.split_whitespace().next().unwrap_or("").to_string(),
                        CodeBlockKind::Indented => String::new(),
                    };
                    b.code = Some((lang, String::new()));
                }
                Tag::List(start) => {
                    b.flush(); // the parent item's own text comes before its sub-list
                    b.lists.push(ListState { next: start });
                }
                Tag::Item => {
                    b.flush();
                    let depth = b.lists.len().saturating_sub(1);
                    let marker = match b.lists.last_mut().and_then(|l| l.next.as_mut()) {
                        Some(n) => {
                            *n += 1;
                            Marker::Number(*n - 1)
                        }
                        None => Marker::Bullet,
                    };
                    b.item = Some((depth, marker));
                    b.inline = Some(Inline::default());
                }
                Tag::Table(_) => {
                    b.flush();
                    b.table = Some((vec![], vec![], false));
                }
                Tag::TableHead => {
                    if let Some(t) = &mut b.table { t.2 = true }
                }
                Tag::TableRow => {
                    if let Some(t) = &mut b.table { t.1.push(vec![]) }
                }
                Tag::TableCell => b.inline = Some(Inline::default()),
                Tag::Emphasis => b.start_mark(Mark::Italic, String::new()),
                Tag::Strong => b.start_mark(Mark::Bold, String::new()),
                Tag::Strikethrough => b.start_mark(Mark::Strike, String::new()),
                Tag::Link { dest_url, .. } => b.start_mark(Mark::Link, dest_url.to_string()),
                Tag::Image { dest_url, .. } => b.push_text(&format!("[image: {dest_url}]")),
                _ => {}
            },
            Event::End(tag) => match tag {
                TagEnd::Paragraph => {
                    if b.item.is_none() {
                        b.flush();
                    }
                }
                TagEnd::Heading(_) => {
                    b.flush();
                    b.heading = None;
                }
                TagEnd::BlockQuote(_) => {
                    b.flush();
                    b.quote = b.quote.saturating_sub(1);
                }
                TagEnd::CodeBlock => {
                    if let Some((lang, text)) = b.code.take() {
                        b.blocks.push(Block::Code { lang, text: text.trim_end_matches('\n').to_string() });
                    }
                }
                TagEnd::List(_) => {
                    b.flush();
                    b.lists.pop();
                }
                TagEnd::Item => b.flush(),
                TagEnd::TableHead => {
                    if let Some(t) = &mut b.table { t.2 = false }
                }
                TagEnd::TableCell => {
                    let cell = b.inline.take().unwrap_or_default();
                    if let Some((head, rows, in_head)) = &mut b.table {
                        if *in_head { head.push(cell) } else if let Some(row) = rows.last_mut() { row.push(cell) }
                    }
                }
                TagEnd::Table => {
                    if let Some((head, rows, _)) = b.table.take() {
                        b.blocks.push(Block::Table { head, rows });
                    }
                }
                TagEnd::Emphasis => b.end_mark(Mark::Italic),
                TagEnd::Strong => b.end_mark(Mark::Bold),
                TagEnd::Strikethrough => b.end_mark(Mark::Strike),
                TagEnd::Link => b.end_mark(Mark::Link),
                _ => {}
            },
            Event::Text(t) => match &mut b.code {
                Some((_, code)) => code.push_str(&t),
                None => b.push_text(&t),
            },
            Event::Code(t) => {
                b.start_mark(Mark::Code, String::new());
                b.push_text(&t);
                b.end_mark(Mark::Code);
            }
            Event::Html(t) | Event::InlineHtml(t) => {
                if b.code.is_none() && !t.trim_start().starts_with("<!--") {
                    b.push_text(t.trim_end_matches('\n'));
                }
            }
            Event::SoftBreak => b.push_text(" "),
            Event::HardBreak => b.push_text("\n"),
            Event::Rule => {
                b.flush();
                b.blocks.push(Block::Rule);
            }
            Event::TaskListMarker(done) => {
                if let Some((_, marker)) = &mut b.item {
                    *marker = Marker::Task(done);
                }
            }
            _ => {}
        }
    }
    b.flush();
    b.blocks
}

// ---------- render ----------

const TEXT: u32 = 0xcdd6f4;
const MUTED: u32 = 0x7f849c;
const LINK: u32 = 0x89b4fa;
const CODE_FG: u32 = 0xf5c2e7;
const CODE_BG: u32 = 0x313244;
const PANEL: u32 = 0x181825;
const LINE: u32 = 0x313244;

fn hsla(c: u32) -> Hsla {
    rgb(c).into()
}

/// One paragraph's text as a single wrapped element. `id` must be unique in the window when it has links.
fn inline(id: ElementId, i: &Inline) -> AnyElement {
    let highlights: Vec<(Range<usize>, HighlightStyle)> = i.marks.iter().map(|(range, mark)| {
        let style = match mark {
            Mark::Bold => HighlightStyle { font_weight: Some(FontWeight::BOLD), ..Default::default() },
            Mark::Italic => HighlightStyle { font_style: Some(FontStyle::Italic), ..Default::default() },
            Mark::Strike => HighlightStyle {
                strikethrough: Some(StrikethroughStyle { thickness: px(1.), color: Some(hsla(MUTED)) }),
                color: Some(hsla(MUTED)),
                ..Default::default()
            },
            // HighlightStyle cannot switch fonts, so inline code is colored, not monospace
            Mark::Code => HighlightStyle {
                color: Some(hsla(CODE_FG)),
                background_color: Some(hsla(CODE_BG)),
                ..Default::default()
            },
            Mark::Link => HighlightStyle {
                color: Some(hsla(LINK)),
                underline: Some(UnderlineStyle { thickness: px(1.), color: Some(hsla(LINK)), wavy: false }),
                ..Default::default()
            },
        };
        (range.clone(), style)
    }).collect();
    let text = StyledText::new(SharedString::from(i.text.clone())).with_highlights(highlights);
    if i.links.is_empty() {
        return text.into_any_element();
    }
    let ranges: Vec<Range<usize>> = i.links.iter().map(|(r, _)| r.clone()).collect();
    let urls: Vec<String> = i.links.iter().map(|(_, u)| u.clone()).collect();
    InteractiveText::new(id, text)
        .on_click(ranges, move |ix, _: &mut Window, cx: &mut App| cx.open_url(&urls[ix]))
        .into_any_element()
}

/// The blocks as elements, for a parent `div().flex_col()`. `scope` keeps link ids apart when two documents are on
/// screen at once (the details pane and, later, a reader).
pub fn render(blocks: &[Block], scope: &str) -> Vec<AnyElement> {
    let id = |ix: usize, sub: usize| ElementId::NamedInteger(format!("md-{scope}-{ix}").into(), sub as u64);
    blocks.iter().enumerate().map(|(ix, block)| match block {
        Block::Heading(level, text) => {
            let d = div().mt_2().font_weight(FontWeight::BOLD).text_color(rgb(TEXT));
            let d = match level {
                1 => d.text_2xl().pb_1().border_b_1().border_color(rgb(LINE)),
                2 => d.text_xl().pb_1().border_b_1().border_color(rgb(LINE)),
                3 => d.text_lg(),
                _ => d.text_base(),
            };
            d.child(inline(id(ix, 0), text)).into_any_element()
        }
        Block::Paragraph(text) => div().child(inline(id(ix, 0), text)).into_any_element(),
        Block::Item { depth, marker, body } => {
            let (mark, color) = match marker {
                Marker::Bullet => (if *depth == 0 { "•" } else { "◦" }.to_string(), MUTED),
                Marker::Number(n) => (format!("{n}."), MUTED),
                Marker::Task(true) => ("☑".to_string(), 0xa6e3a1),
                Marker::Task(false) => ("☐".to_string(), MUTED),
            };
            div().flex().gap_2().pl(px(4. + 20. * *depth as f32))
                .child(div().w(px(22.)).flex_none().text_color(rgb(color)).child(mark))
                .child(div().flex_1().min_w_0()
                    .when(*marker == Marker::Task(true), |d| d.text_color(rgb(MUTED)))
                    .child(inline(id(ix, 0), body)))
                .into_any_element()
        }
        Block::Quote(text) => div().pl_3().border_l_2().border_color(rgb(LINE)).text_color(rgb(MUTED))
            .child(inline(id(ix, 0), text)).into_any_element(),
        Block::Code { lang, text } => div().id(id(ix, 0)).rounded_md().bg(rgb(PANEL)).border_1().border_color(rgb(LINE))
            .p_3().overflow_x_scroll().font_family("monospace").text_sm()
            .when(!lang.is_empty(), |d| d.child(div().text_xs().text_color(rgb(MUTED)).child(lang.clone())))
            .children(text.lines().map(|l| div().whitespace_nowrap().child(if l.is_empty() { " ".to_string() } else { l.to_string() })))
            .into_any_element(),
        Block::Table { head, rows } => {
            let cell = |c: &Inline, sub: usize, bold: bool| div().flex_1().min_w_0().px_2().py_1()
                .border_r_1().border_color(rgb(LINE))
                .when(bold, |d| d.font_weight(FontWeight::BOLD).bg(rgb(PANEL)))
                .child(inline(id(ix, sub), c));
            let mut sub = 0;
            let mut next = || { sub += 1; sub };
            div().flex().flex_col().border_1().border_color(rgb(LINE)).rounded_md().text_sm()
                .child(div().flex().children(head.iter().map(|c| cell(c, next(), true)).collect::<Vec<_>>()))
                .children(rows.iter().map(|row| div().flex().border_t_1().border_color(rgb(LINE))
                    .children(row.iter().map(|c| cell(c, next(), false)).collect::<Vec<_>>())).collect::<Vec<_>>())
                .into_any_element()
        }
        Block::Rule => div().h(px(1.)).my_2().bg(rgb(LINE)).into_any_element(),
    }).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ticket_shapes() {
        let md = "Intro with **bold**, `code` and [a link](https://x.y).\n\n### What exists\n- `a.js`: one\n- two\n  - nested\n\n### Acceptance criteria\n- [ ] open\n- [x] done\n\n1. first\n2. second\n\n> quoted\n\n```rust\nfn main() {}\n```\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n---\n";
        let blocks = parse(md);
        let kinds: Vec<String> = blocks.iter().map(|b| match b {
            Block::Heading(l, i) => format!("h{l}:{}", i.text),
            Block::Paragraph(i) => format!("p:{}", i.text),
            Block::Item { depth, marker, body } => format!("li{depth}:{marker:?}:{}", body.text),
            Block::Quote(i) => format!("q:{}", i.text),
            Block::Code { lang, text } => format!("code:{lang}:{text}"),
            Block::Table { head, rows } => format!("table:{}x{}", head.len(), rows.len()),
            Block::Rule => "hr".into(),
        }).collect();
        assert_eq!(kinds, vec![
            "p:Intro with bold, code and a link.",
            "h3:What exists",
            "li0:Bullet:a.js: one",
            "li0:Bullet:two",
            "li1:Bullet:nested",
            "h3:Acceptance criteria",
            "li0:Task(false):open",
            "li0:Task(true):done",
            "li0:Number(1):first",
            "li0:Number(2):second",
            "q:quoted",
            "code:rust:fn main() {}",
            "table:2x1",
            "hr",
        ]);
        let Block::Paragraph(p) = &blocks[0] else { panic!() };
        let marks: Vec<(&str, Mark)> = p.marks.iter().map(|(r, m)| (&p.text[r.clone()], *m)).collect();
        assert_eq!(marks, vec![("bold", Mark::Bold), ("code", Mark::Code), ("a link", Mark::Link)]);
        assert_eq!(p.links[0].1, "https://x.y");
    }

    #[test]
    fn japanese_offsets_stay_on_char_boundaries() {
        let blocks = parse("データと **RAG** の `棚`");
        let Block::Paragraph(p) = &blocks[0] else { panic!() };
        for (r, _) in &p.marks {
            assert!(p.text.is_char_boundary(r.start) && p.text.is_char_boundary(r.end));
        }
    }
}
