//! Markdown for the reader: Issue bodies, comments and reports, in two halves:
//!
//!   parse()          - pulldown-cmark events -> a small list of Blocks. A copy of task-gpui's (gpui/src/markdown.rs),
//!                      so that both read the same text the same way, but for emphasis next to Japanese letters (hinted()).
//!                      Also keeps where each block starts.
//!   markdown_lines() - Blocks -> ratatui Lines, in the terminal's own 16 colors. tui.rs wraps them.

use pulldown_cmark::{CodeBlockKind, Event, HeadingLevel, Options, Parser, Tag, TagEnd};
use ratatui::layout::Alignment;
use ratatui::style::{Color, Style, Stylize};
use ratatui::text::{Line, Span};
use std::cell::RefCell;
use std::ops::Range;
use super::tui::{clip_spans, cols, wrap_line};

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

/// The space above a block in the source: none, a blank line, or a line with only the quote's ">".
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Gap {
    None,
    Blank,
    Quote,
}

// ---------- parse ----------

struct ListState {
    next: Option<u64>, // the next number, for an ordered list
}

#[derive(Default)]
struct Builder {
    blocks: Vec<(usize, Block)>, // with the offset each starts at in the source
    at: usize,                   // where the block being collected starts
    comment: bool,               // inside an HTML comment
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
        self.inline().text.push_str(&without_hints(t).replace('\t', "    ")); // a tab has no width on a terminal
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
        self.blocks.push((self.at, block));
    }

    /// The part of some HTML that is outside comments. A comment may go on over several events, one for each line.
    fn outside_comments(&mut self, mut html: &str) -> String {
        let mut shown = String::new();
        loop {
            let (before, after) = html.split_once(if self.comment { "-->" } else { "<!--" }).unwrap_or((html, ""));
            if !self.comment {
                shown.push_str(before);
            }
            if before.len() == html.len() {
                return shown;
            }
            self.comment = !self.comment;
            html = after;
        }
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

fn options() -> Options {
    Options::ENABLE_TABLES | Options::ENABLE_TASKLISTS | Options::ENABLE_STRIKETHROUGH
}

/// Put next to some `**` before the text is read, and taken out of all that is read. A punctuation mark of an old
/// shorthand, so that no text has it.
const HINT: char = '\u{1BC9F}';

/// Taken as a letter, and as long as a HINT: next to a `_` in a URL, it keeps the `_` from being emphasis.
const LETTER: char = '\u{10FFFD}';

fn without_hints(t: &str) -> String {
    t.replace([HINT, LETTER], "")
}

/// What may stand just inside emphasis: at its start, at its end, and at both.
const OPENING: &str = "「『（［｛【〈《〔〖“‘〝([{<";
const CLOSING: &str = "」』）］｝】〉》〕〗”’〟)]}>。、．，！？：；…!?:;,";
const EITHER: &str = "\"'`*_";

/// Punctuation that only Japanese text has: not the curly quotes, dashes and `…`, which English has too.
fn japanese_punctuation(c: char) -> bool {
    matches!(c, '\u{3001}'..='\u{3003}' | '\u{3008}'..='\u{3011}' | '\u{3014}'..='\u{301F}' | '・' | '！'..='／'
        | '：'..='＠' | '［'..='｀' | '｛'..='･')
}

/// Whether pulldown-cmark takes `c` as punctuation, as it does emoji, arrows, units and other symbols. It does not tell,
/// so it is asked: only after a letter can `**` end emphasis right before another letter. A hint next to a character
/// that it takes as a letter (the end of `⚠️`, for one) would stop emphasis that works without it.
fn punctuation(c: char) -> bool {
    !c.is_alphanumeric() && !c.is_whitespace()
        && !Parser::new(&format!("**a{c}**b")).any(|e| e == Event::Start(Tag::Strong))
}

fn japanese_letter(c: char) -> bool {
    c.is_alphanumeric() && matches!(c, '\u{3005}'..='\u{30FF}' | '\u{3400}'..='\u{9FFF}' | '\u{F900}'..='\u{FAFF}'
        | '\u{FF10}'..='\u{FF9F}' | '\u{20000}'..='\u{3FFFF}')
}

/// Whether a run of `*` or `_` needs a hint between it and `outer`, a letter. CommonMark does not let the run start or
/// end emphasis there when `inner`, on its other side, is punctuation: it expects a space, which Japanese does not have.
/// `others` are the marks that belong on the other end of emphasis.
fn needs_hint(run: &str, inner: char, outer: char, fits: &str, others: &str) -> bool {
    if !outer.is_alphanumeric() || !(japanese_letter(outer) || japanese_punctuation(inner)) {
        return false; // English is read as CommonMark says
    }
    // `*` and `_` are also in globs and names (`*.md`), so only brackets, quotes and the ends of sentences count there
    let any = run.starts_with("**") && inner != '/' && !others.contains(inner) && punctuation(inner);
    any || fits.contains(inner) || EITHER.contains(inner)
}

/// The text with a HINT at each run of `*` or `_` that needs one, and where they are in the result. With it, the run
/// can both start and end emphasis, and pulldown-cmark pairs the runs as it always does.
fn hinted(src: &str) -> (String, Vec<usize>) {
    let (mut out, mut hints, mut at) = (String::with_capacity(src.len()), vec![], 0);
    let mut urls = urls(src).into_iter().peekable();
    while let Some(start) = src[at..].find(['*', '_']).map(|n| at + n) {
        let mark = src.as_bytes()[start] as char;
        let end = src[start..].find(|c| c != mark).map_or(src.len(), |n| start + n);
        let run = &src[start..end];
        out.push_str(&src[at..start]);
        at = end;
        let (before, after) = (src[..start].chars().next_back(), src[end..].chars().next());
        let (Some(before), Some(after)) = (before, after) else {
            out.push_str(run);
            continue;
        };
        while urls.next_if(|url| url.end <= start).is_some() {}
        if mark == '_' && urls.peek().is_some_and(|url| url.contains(&start)) {
            for part in [LETTER.to_string().as_str(), run, LETTER.to_string().as_str()] {
                if part != run {
                    hints.push(out.len());
                }
                out.push_str(part);
            }
            continue;
        }
        if needs_hint(run, after, before, OPENING, CLOSING) {
            hints.push(out.len());
            out.push(HINT);
        }
        out.push_str(run);
        if needs_hint(run, before, after, CLOSING, OPENING) {
            hints.push(out.len());
            out.push(HINT);
        }
    }
    out.push_str(&src[at..]);
    (out, hints)
}

/// The blocks, each with the offset in `src` it starts at.
fn parse(src: &str) -> Vec<(usize, Block)> {
    let (src, hints) = hinted(src);
    let mut b = Builder::default();
    for (event, range) in Parser::new_ext(&src, options()).into_offset_iter() {
        if b.inline.is_none() {
            b.at = range.start; // no text collected yet: a block that starts now starts here
        }
        match event {
            Event::Start(tag) => match tag {
                Tag::Paragraph => {
                    // a loose list item: a second paragraph in the same item continues it on a new line
                    if b.item.is_none() {
                        b.flush();
                    } else if b.inline.as_ref().is_some_and(|i| !i.is_blank()) {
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
                        CodeBlockKind::Fenced(l) => without_hints(l.split_whitespace().next().unwrap_or("")),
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
                Tag::Link { dest_url, .. } => b.start_mark(Mark::Link, without_hints(&dest_url)),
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
                TagEnd::HtmlBlock => {
                    b.comment = false;
                    if b.item.is_none() {
                        b.flush();
                    }
                }
                TagEnd::CodeBlock => {
                    if let Some((lang, text)) = b.code.take() {
                        b.blocks.push((b.at, Block::Code { lang, text: text.trim_end_matches('\n').replace('\t', "    ") }));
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
                        b.blocks.push((b.at, Block::Table { head, rows }));
                    }
                }
                TagEnd::Emphasis => b.end_mark(Mark::Italic),
                TagEnd::Strong => b.end_mark(Mark::Bold),
                TagEnd::Strikethrough => b.end_mark(Mark::Strike),
                TagEnd::Link => b.end_mark(Mark::Link),
                _ => {}
            },
            Event::Text(t) => match &mut b.code {
                Some((_, code)) => code.push_str(&without_hints(&t)),
                None => b.push_text(&t),
            },
            Event::Code(t) => {
                b.start_mark(Mark::Code, String::new());
                b.push_text(&t);
                b.end_mark(Mark::Code);
            }
            Event::Html(t) => {
                // a line of an HTML block: shown as it is, on a line of its own
                let shown = b.outside_comments(t.trim_end_matches('\n'));
                if !shown.trim().is_empty() {
                    if b.inline.as_ref().is_some_and(|i| !i.is_blank()) {
                        b.push_text("\n");
                    }
                    b.push_text(&shown);
                }
            }
            Event::InlineHtml(t) => {
                let shown = b.outside_comments(&t);
                b.push_text(&shown);
            }
            // task-gpui joins the lines with a space; here they stay lines, as in a GitHub Issue
            Event::SoftBreak => b.push_text("\n"),
            Event::HardBreak => b.push_text("\n"),
            Event::Rule => {
                b.flush();
                b.blocks.push((range.start, Block::Rule));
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
    for (_, block) in &mut b.blocks {
        match block {
            Block::Heading(_, i) | Block::Paragraph(i) | Block::Quote(i) | Block::Item { body: i, .. } => link_urls(i),
            Block::Table { head, rows } => head.iter_mut().chain(rows.iter_mut().flatten()).for_each(link_urls),
            Block::Code { .. } | Block::Rule => {}
        }
    }
    let in_src = |at: usize| at - hints.partition_point(|h| *h < at) * HINT.len_utf8();
    b.blocks.into_iter().map(|(at, block)| (in_src(at), block)).collect()
}

/// Where the URLs in a text are. One ends before Japanese text, and before the punctuation of the sentence it is in.
fn urls(text: &str) -> Vec<Range<usize>> {
    let (mut out, mut from) = (vec![], 0);
    while let Some(start) = text[from..].find("http").map(|at| from + at) {
        from = start + 4;
        let rest = &text[start..];
        let Some(scheme) = ["https://", "http://"].iter().find(|s| rest.starts_with(**s)) else { continue };
        let mut url = &rest[..rest.find(|c: char| !c.is_ascii_graphic() || "<>\"`|\\^{}[]".contains(c)).unwrap_or(rest.len())];
        let mut unopened = url.matches(')').count().saturating_sub(url.matches('(').count());
        while let Some(last) = url.chars().next_back() {
            match last {
                ')' if unopened > 0 => unopened -= 1,
                '.' | ',' | ':' | ';' | '!' | '?' | '\'' | '*' | '_' | '~' => {}
                _ => break,
            }
            url = &url[..url.len() - 1];
        }
        if url.len() > scheme.len() {
            out.push(start..start + url.len());
            from = start + url.len();
        }
    }
    out
}

/// Makes links of the URLs written as they are, as GitHub does: not those in `code` or in a link. Nor one with emphasis
/// inside: its `*` are gone from the text, so it would open another page.
fn link_urls(i: &mut Inline) {
    for range in urls(&i.text) {
        let taken = i.marks.iter().any(|(r, m)| match m {
            Mark::Code | Mark::Link => r.start < range.end && range.start < r.end,
            _ => range.start < r.start && r.start < range.end,
        });
        if !taken {
            i.marks.insert(0, (range.clone(), Mark::Link)); // the inner mark comes first
            i.links.push((range.clone(), i.text[range].to_string()));
        }
    }
}

// ---------- draw ----------

thread_local! {
    /// The URLs drawn so far. A link's text has its URL's number as the color of its underline: that stays with it when
    /// it is wrapped, or put in a table or a frame. The reader finds it on the screen it drew, and takes it off there.
    static URLS: RefCell<Vec<String>> = const { RefCell::new(vec![]) };
}

/// The text's style with its URL. Only web pages: an Issue has other people's text, and a `file:` or an app's own URL
/// would start something on this machine. On Windows, not what `cmd /C start` reads as more than a URL either.
fn linked(style: Style, url: &str) -> Style {
    let web = ["https://", "http://"].iter().any(|s| url.starts_with(s)) && !url.contains(|c: char| c.is_control() || c == ' ');
    if !web || cfg!(windows) && url.contains(['&', '|', '<', '>', '^', '%', '"']) {
        return style;
    }
    let n = URLS.with_borrow_mut(|urls| urls.iter().position(|u| u == url).unwrap_or_else(|| {
        urls.push(url.to_string());
        urls.len() - 1
    }));
    style.underline_color(Color::from_u32(n as u32))
}

/// The URL of a cell with this underline color.
pub fn url_of(color: Color) -> Option<String> {
    let Color::Rgb(r, g, b) = color else { return None };
    URLS.with_borrow(|urls| urls.get(u32::from_be_bytes([0, r, g, b]) as usize).cloned())
}

/// A URL that is a link.
pub fn link_span(url: &str) -> Span<'static> {
    Span::styled(url.to_string(), linked(marked(Style::new(), Mark::Link), url))
}

/// The bar at the start of every row of a quote.
pub const QUOTE: &str = "▎ ";

fn bar() -> Span<'static> {
    QUOTE.dark_gray()
}

/// A mark's look over the text's own style.
fn marked(style: Style, mark: Mark) -> Style {
    match mark {
        Mark::Bold => style.bold(),
        Mark::Italic => style.italic(),
        Mark::Code => style.magenta(),
        Mark::Strike => style.crossed_out().dim(),
        Mark::Link => style.blue().underlined(),
    }
}

/// Part of a text (without line breaks) as spans over `base`. It is cut wherever a mark starts or ends, and each piece
/// gets the styles of all the marks over it; the inner one, first in `marks`, wins where two set the same. A link's
/// URL comes after its text, dimmed, unless the text is the URL.
fn spans(i: &Inline, part: Range<usize>, base: Style) -> Vec<Span<'static>> {
    let mut cuts: Vec<usize> = i.marks.iter().flat_map(|(r, _)| [r.start, r.end])
        .filter(|at| part.contains(at)).chain([part.start, part.end]).collect();
    cuts.sort_unstable();
    cuts.dedup();
    let mut out = vec![];
    for cut in cuts.windows(2) {
        let style = i.marks.iter().rev().filter(|(r, _)| r.start <= cut[0] && cut[1] <= r.end)
            .fold(base, |style, (_, mark)| marked(style, *mark));
        let link = i.links.iter().find(|(r, _)| r.start <= cut[0] && cut[1] <= r.end);
        let style = link.map_or(style, |(_, url)| linked(style, url));
        out.push(Span::styled(i.text[cut[0]..cut[1]].to_string(), style));
        for (r, url) in i.links.iter().filter(|(r, _)| r.end == cut[1]) {
            if i.text[r.clone()] != *url {
                out.push(Span::styled(format!(" {url}"), linked(Style::new().dim(), url)));
            }
        }
    }
    out
}

/// Where each line of a text is in it.
fn line_ranges(text: &str) -> Vec<Range<usize>> {
    let mut at = 0;
    text.split('\n').map(|l| {
        let start = at;
        at += l.len() + 1;
        start..start + l.len()
    }).collect()
}

/// The title in a line that is all bold, which the reader takes as a heading: "**作ったもの**", "**Done**:".
fn bold_title(i: &Inline, line: &Range<usize>) -> Option<Range<usize>> {
    let (title, _) = i.marks.iter().find(|(r, m)| *m == Mark::Bold && r.start == line.start && r.end <= line.end)?;
    matches!(i.text[title.end..line.end].trim_end(), "" | ":" | "：").then(|| title.clone())
}

/// A heading: a colored mark ("■", or "▸" and "▾" for a section that opens and closes), then its title in bold,
/// underlined at level 1. Its `code` has no color of its own.
fn heading(level: usize, title: &Inline, part: Range<usize>, mark: &str) -> Line<'static> {
    let style = if level == 1 { Style::new().bold().underlined() } else { Style::new().bold() };
    let mark_style = if level <= 2 { Style::new().bold().cyan() } else { Style::new().cyan() };
    let mut out = vec![Span::styled(format!("{mark} "), mark_style)];
    let mut title = title.clone();
    for (_, mark) in title.marks.iter_mut().filter(|(_, m)| *m == Mark::Code) {
        *mark = Mark::Bold;
    }
    out.extend(spans(&title, part, style));
    Line::from(out)
}

/// A heading as the reader draws it, from its title in Markdown.
pub fn heading_line(level: usize, title: &str, mark: &str) -> Line<'static> {
    let title = match parse(&format!("# {title}")).into_iter().next() {
        Some((_, Block::Heading(_, title))) => title,
        _ => Inline { text: title.to_string(), ..Inline::default() },
    };
    heading(level, &title, 0..title.text.len(), mark)
}

/// Whether a line is of a table. How many lines a table takes depends on the width, so to keep a place in the text at
/// another width, a table counts as one line. Only a table's lines say that they are aligned left, as all are.
pub fn in_table(line: &Line) -> bool {
    line.alignment == Some(Alignment::Left)
}

/// Columns a table's column keeps when the table is too wide, and the rows its cells may take side by side.
const NARROWEST: usize = 8;
const TALLEST: usize = 6;

/// Cells side by side, each wrapped within its width.
fn row_lines(cells: &[Line<'static>], widths: &[usize], between: &Span<'static>, lines: &mut Vec<Line<'static>>) {
    let cells: Vec<_> = cells.iter().zip(widths).map(|(c, w)| wrap_line(c, *w)).collect();
    for y in 0..cells.iter().map(Vec::len).max().unwrap_or(0) {
        let mut out = vec![];
        for (i, (cell, w)) in cells.iter().zip(widths).enumerate() {
            if i > 0 {
                out.push(between.clone());
            }
            out.extend(clip_spans(cell.get(y).map_or(vec![], |l| l.spans.clone()), *w, i + 1 < cells.len()));
        }
        lines.push(Line::from(out));
    }
}

/// A table with its columns lined up. When it is wider than `width`, its cells wrap, with a rule between the rows;
/// when that makes them too tall to read across, each row becomes a list of its cells, every one after its column's name.
fn table_lines(head: &[Inline], rows: &[Vec<Inline>], width: usize, lines: &mut Vec<Line<'static>>) {
    let cell = |c: &Inline, style: Style| Line::from(spans(c, 0..c.text.len(), style));
    let names: Vec<_> = head.iter().map(|c| cell(c, Style::new().bold())).collect();
    let cells: Vec<Vec<_>> = rows.iter().map(|r| r.iter().map(|c| cell(c, Style::new())).collect()).collect();
    let n = names.len();
    let mut whole = vec![0; n]; // the widths that need no wrapping
    for row in cells.iter().chain([&names]) {
        for (w, c) in whole.iter_mut().zip(row) {
            *w = (*w).max(c.width());
        }
    }
    let room = width.saturating_sub(3 * n.saturating_sub(1));
    let fits = whole.iter().sum::<usize>() <= room;
    let mut widths = whole.clone();
    if !fits {
        // a column with four times the text gets twice the width: long cells stay short, and short ones readable
        widths.iter_mut().for_each(|w| *w = (*w).min(NARROWEST));
        while widths.iter().sum::<usize>() < room {
            let Some(i) = (0..n).filter(|&i| widths[i] < whole[i])
                .max_by_key(|&i| whole[i] * 10_000 / (widths[i] * widths[i])) else { break };
            widths[i] += 1;
        }
        let tallest = cells.iter().flat_map(|r| r.iter().zip(&widths)).map(|(c, w)| wrap_line(c, *w).len()).max().unwrap_or(0);
        if n > 1 && (cells.is_empty() || widths.iter().sum::<usize>() > room || n > 2 && tallest > TALLEST) {
            return list_lines(head, rows, width, lines);
        }
    }
    let rule = Line::from(widths.iter().map(|w| "─".repeat(*w)).collect::<Vec<_>>().join("─┼─")).dim();
    let between = " │ ".dim();
    row_lines(&names, &widths, &between, lines);
    for (i, row) in cells.iter().enumerate() {
        if i == 0 || !fits {
            lines.push(rule.clone());
        }
        row_lines(row, &widths, &between, lines);
    }
    if cells.is_empty() {
        lines.push(rule);
    }
}

/// A table's rows one under the other: each cell on rows of its own after its column's name, the first one in bold.
fn list_lines(head: &[Inline], rows: &[Vec<Inline>], width: usize, lines: &mut Vec<Line<'static>>) {
    let names: Vec<_> = head.iter().map(|c| Line::from(spans(c, 0..c.text.len(), Style::new().dim()))).collect();
    let name = names.iter().map(Line::width).max().unwrap_or(0).min(width / 3).max(1);
    let widths = [name, width.saturating_sub(name + 2).max(1)];
    let rows: Vec<_> = rows.iter().filter(|row| row.iter().any(|c| !c.is_blank())).collect();
    if rows.is_empty() {
        lines.extend(head.iter().filter(|c| !c.is_blank()).map(|c| Line::from(spans(c, 0..c.text.len(), Style::new().bold()))));
    }
    for (i, row) in rows.into_iter().enumerate() {
        if i > 0 {
            lines.push(Line::from("─".repeat(width)).dim());
        }
        for (n, (cell, name)) in row.iter().zip(&names).enumerate().filter(|(_, (c, _))| !c.is_blank()) {
            let style = if n == 0 { Style::new().bold() } else { Style::new() };
            let cell = Line::from(spans(cell, 0..cell.text.len(), style));
            row_lines(&[name.clone(), cell], &widths, &Span::raw("  "), lines);
        }
    }
}

/// Where the reader ends a list item or a table though Markdown goes on with it: at a line without indent right under
/// an item's text, and at a line without "|" right under a table. People write their next sentence there.
fn cuts(src: &str) -> Vec<usize> {
    let (mut out, mut items, mut quotes, mut done) = (vec![], 0, 0, false);
    for (event, range) in Parser::new_ext(src, options()).into_offset_iter() {
        match event {
            Event::Start(Tag::Item) => (items, done) = (items + 1, false),
            Event::End(TagEnd::Item) => items -= 1,
            Event::Start(Tag::BlockQuote(_)) => quotes += 1,
            Event::End(TagEnd::BlockQuote(_)) => quotes -= 1,
            Event::Start(Tag::Paragraph | Tag::Table(_)) => done = false,
            Event::SoftBreak | Event::HardBreak if items > 0 && quotes == 0 && !done => {
                let Some(next) = src[range.start..].find('\n').map(|n| range.start + n + 1) else { continue };
                if !src[next..].starts_with([' ', '\t']) {
                    out.push(next);
                    done = true;
                }
            }
            Event::Start(Tag::TableRow) if quotes == 0 && !done => {
                let start = src[..range.start].rfind('\n').map_or(0, |n| n + 1);
                if !src[start..].lines().next().unwrap_or("").contains('|') {
                    out.push(start);
                    done = true;
                }
            }
            _ => {}
        }
    }
    out
}

/// The space above the line that `at` is on.
fn gap(src: &str, at: usize) -> Gap {
    let Some(end) = src[..at].rfind('\n') else { return Gap::None };
    let above = src[..end].rsplit('\n').next().unwrap_or("").trim();
    if above.is_empty() {
        Gap::Blank
    } else if above.chars().all(|c| matches!(c, '>' | ' ')) {
        Gap::Quote
    } else {
        Gap::None
    }
}

/// The blocks as the reader takes them, each with the space above it in the source.
fn blocks(markdown: &str) -> Vec<(Gap, Block)> {
    let src = markdown.replace("\r\n", "\n");
    let cuts = cuts(&src);
    let mut split = src.clone();
    for at in cuts.iter().rev() {
        split.insert(*at, '\n');
    }
    // an offset in `split` without the line breaks put in before it, which are no space above a block
    let in_src = |at: usize| at - cuts.iter().enumerate().filter(|(n, cut)| **cut + n < at).count();
    parse(&split).into_iter().map(|(at, block)| (gap(&src, in_src(at)), block)).collect()
}

/// Markdown drawn for reading: headings in bold with a mark, lists with even indents, quotes behind a bar, links with
/// their URL, code blocks in a frame, and tables with their columns lined up within `width`.
pub fn markdown_lines(markdown: &str, width: usize, lines: &mut Vec<Line<'static>>) {
    // a heading has a blank row above, so that it stands apart from the text
    let blank = |lines: &mut Vec<Line<'static>>| {
        if lines.last().is_some_and(|l| l.width() > 0) {
            lines.push(Line::default());
        }
    };
    let mut after_quote = false;
    for (gap, block) in blocks(markdown) {
        let quote = matches!(block, Block::Quote(_));
        match gap {
            Gap::Quote if quote && after_quote => lines.push(Line::from(bar())),
            Gap::None => {}
            _ => blank(lines),
        }
        after_quote = quote;
        match block {
            Block::Heading(level, title) => {
                blank(lines);
                lines.push(heading(level as usize, &title, 0..title.text.len(), "■"));
            }
            Block::Paragraph(text) => for part in line_ranges(&text.text) {
                match bold_title(&text, &part) {
                    Some(title) => {
                        blank(lines);
                        lines.push(heading(3, &text, title, "■"));
                    }
                    None => lines.push(Line::from(spans(&text, part, Style::new()))),
                }
            },
            Block::Item { depth, marker, body } => {
                let done = marker == Marker::Task(true);
                let bullet = if depth < 2 { "•" } else { "◦" };
                let indent = "  ".repeat(depth + 1);
                let mut row = match marker {
                    Marker::Bullet => vec![Span::raw(format!("{indent}{bullet} "))],
                    Marker::Number(n) => vec![Span::raw(format!("{indent}{n}. "))],
                    Marker::Task(false) => vec![Span::raw(format!("{indent}{bullet} ☐ "))],
                    Marker::Task(true) => vec![Span::raw(format!("{indent}{bullet} ")), "☑".green(), Span::raw(" ")],
                };
                let under = " ".repeat(row.iter().map(|s| cols(&s.content)).sum());
                let style = if done { Style::new().dim() } else { Style::new() };
                for part in line_ranges(&body.text) {
                    row.extend(spans(&body, part, style));
                    lines.push(Line::from(std::mem::replace(&mut row, vec![Span::raw(under.clone())])));
                }
            }
            Block::Quote(text) => for part in line_ranges(&text.text) {
                let mut row = vec![bar()];
                row.extend(spans(&text, part, Style::new().dim()));
                lines.push(Line::from(row));
            },
            Block::Code { lang, text } => {
                lines.push(Line::from(format!("┌─ {lang}")).dim());
                lines.extend(text.split('\n').map(|l| Line::from(vec!["│ ".dim(), Span::raw(l.to_string())])));
                lines.push(Line::from("└─").dim());
            }
            Block::Table { head, rows } => {
                let start = lines.len();
                table_lines(&head, &rows, width, lines);
                lines[start..].iter_mut().for_each(|l| l.alignment = Some(Alignment::Left)); // see in_table
            }
            Block::Rule => lines.push(Line::from("─".repeat(width)).dim()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use ratatui::backend::TestBackend;
    use ratatui::buffer::Cell;
    use ratatui::style::{Color, Modifier};
    use ratatui::text::Text;
    use ratatui::Terminal;

    fn text(md: &str) -> Vec<String> {
        let mut lines = vec![];
        markdown_lines(md, 40, &mut lines);
        lines.iter().map(|l| l.to_string()).collect()
    }

    /// The Markdown drawn on a screen; `at` finds a text on it, whose cells must all look the same.
    struct Screen(Vec<Vec<Cell>>);

    impl Screen {
        fn new(md: &str) -> Self {
            let (mut lines, w, h) = (vec![], 60, 30);
            markdown_lines(md, w as usize, &mut lines);
            let mut term = Terminal::new(TestBackend::new(w, h)).unwrap();
            let buf = term.draw(|f| f.render_widget(Text::from(lines), f.area())).unwrap().buffer.clone();
            Screen((0..h).map(|y| (0..w).map(|x| buf[(x, y)].clone()).collect()).collect())
        }

        fn at(&self, text: &str) -> (Color, Modifier) {
            let want: Vec<String> = Line::from(text.to_string()).styled_graphemes(Style::new()).map(|g| g.symbol.to_string()).collect();
            for row in &self.0 {
                for x in 0..row.len() {
                    let (mut cells, mut at) = (vec![], x);
                    while cells.len() < want.len() && at < row.len() && row[at].symbol() == want[cells.len()] {
                        cells.push(&row[at]);
                        at += cols(row[at].symbol()).max(1);
                    }
                    if cells.len() == want.len() {
                        let look = (cells[0].fg, cells[0].modifier);
                        assert!(cells.iter().all(|c| (c.fg, c.modifier) == look && c.bg == Color::Reset), "{text}: {cells:?}");
                        return look;
                    }
                }
            }
            panic!("{text} is not on the screen");
        }
    }

    const PLAIN: (Color, Modifier) = (Color::Reset, Modifier::empty());

    /// The same input and the same blocks as the test of this name in gpui/src/markdown.rs.
    #[test]
    fn ticket_shapes() {
        let md = "Intro with **bold**, `code` and [a link](https://x.y).\n\n### What exists\n- `a.js`: one\n- two\n  - nested\n\n### Acceptance criteria\n- [ ] open\n- [x] done\n\n1. first\n2. second\n\n> quoted\n\n```rust\nfn main() {}\n```\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n---\n";
        let blocks: Vec<Block> = parse(md).into_iter().map(|(_, b)| b).collect();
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
    fn nested_marks_in_japanese_are_cut_between_characters_and_keep_both_styles() {
        let s = Screen::new("前 **太字の中の `code` と [リンク](https://example.com)** 後");
        assert_eq!(s.at("前 "), PLAIN);
        assert_eq!(s.at("太字の中の "), (Color::Reset, Modifier::BOLD));
        assert_eq!(s.at("code"), (Color::Magenta, Modifier::BOLD));
        assert_eq!(s.at(" と "), (Color::Reset, Modifier::BOLD));
        assert_eq!(s.at("リンク"), (Color::Blue, Modifier::BOLD | Modifier::UNDERLINED));
        assert_eq!(s.at(" https://example.com"), (Color::Reset, Modifier::DIM));
        assert_eq!(s.at(" 後"), PLAIN);
        // three deep, and the inner mark's color wins
        let s = Screen::new("~~消す*斜体`値`*~~**太字** [`コード`](https://a.b)");
        let strike = Modifier::CROSSED_OUT | Modifier::DIM;
        assert_eq!(s.at("消す"), (Color::Reset, strike));
        assert_eq!(s.at("斜体"), (Color::Reset, strike | Modifier::ITALIC));
        assert_eq!(s.at("値"), (Color::Magenta, strike | Modifier::ITALIC));
        assert_eq!(s.at("太字"), (Color::Reset, Modifier::BOLD));
        assert_eq!(s.at("コード"), (Color::Magenta, Modifier::UNDERLINED));
    }

    #[test]
    fn each_element_has_its_look_on_the_screen() {
        let s = Screen::new("*slanted* ~~gone~~ `code` [文](https://x.y/z) <https://same.url>\n\n> 引用の文\n\n- one\n  - two\n    - three\n\
                             - [x] done `it`\n- [ ] open\n\n---\n\n![alt](https://i.mg)");
        assert_eq!(s.at("slanted"), (Color::Reset, Modifier::ITALIC));
        assert_eq!(s.at("gone"), (Color::Reset, Modifier::CROSSED_OUT | Modifier::DIM));
        assert_eq!(s.at("code"), (Color::Magenta, Modifier::empty()));
        assert_eq!(s.at("文"), (Color::Blue, Modifier::UNDERLINED));
        assert_eq!(s.at(" https://x.y/z"), (Color::Reset, Modifier::DIM));
        assert_eq!(s.at("▎"), (Color::DarkGray, Modifier::empty()));
        assert_eq!(s.at("引用の文"), (Color::Reset, Modifier::DIM));
        assert_eq!(s.at("• one"), PLAIN);
        assert_eq!(s.at("    • two"), PLAIN);
        assert_eq!(s.at("      ◦ three"), PLAIN);
        assert_eq!(s.at("☑"), (Color::Green, Modifier::empty()));
        assert_eq!(s.at("done "), (Color::Reset, Modifier::DIM));
        assert_eq!(s.at("☐ open"), PLAIN);
        assert_eq!(s.at(&"─".repeat(60)), (Color::Reset, Modifier::DIM));
        assert_eq!((s.at("[image: "), s.at("https://i.mg")), (PLAIN, (Color::Blue, Modifier::UNDERLINED)));
    }

    #[test]
    fn a_link_whose_text_is_its_url_shows_it_once() {
        assert_eq!(text("<https://same.url> [a](https://b.c)"), ["https://same.url a https://b.c"]);
    }

    #[test]
    fn html_comments_are_not_shown_and_the_text_around_them_is() {
        assert_eq!(text("<!-- task-hub review: pass -->\nresult\n\n<!--\nlong\n\n**one**\n-->\n\na <!-- b --> c\n\n<!-- d --> e"),
                   ["result", "", "a  c", "", " e"]);
        assert_eq!(text("<details>\n<summary>more</summary>\n\ninside"), ["<details>", "<summary>more</summary>", "", "inside"]);
        assert_eq!(text("```\n<!-- kept -->\n```"), ["┌─ ", "│ <!-- kept -->", "└─"]);
    }

    #[test]
    fn line_breaks_and_blank_lines_stay_as_written() {
        assert_eq!(text("a\nb\n\n\nc\r\n\r\nd\n"), ["a", "b", "", "c", "", "d"]);
        assert_eq!(text("- a\n  more\n\n  para\n- b\n\n- c"), ["  • a", "    more", "    para", "  • b", "", "  • c"]);
        assert_eq!(text("> a\n> b\n>\n> c\n\n> d"), ["▎ a", "▎ b", "▎ ", "▎ c", "", "▎ d"]);
        assert_eq!(text("```\n\tx\n\n  y\n```"), ["┌─ ", "│     x", "│ ", "│   y", "└─"]);
    }

    #[test]
    fn a_url_written_as_it_is_is_a_link_up_to_the_text_around_it() {
        let urls = |md: &str| -> Vec<String> {
            let of = |i: &Inline| i.links.iter().map(|(r, url)| {
                assert_eq!(i.text[r.clone()], *url);
                url.clone()
            }).collect::<Vec<_>>();
            parse(md).iter().flat_map(|(_, b)| match b {
                Block::Heading(_, i) | Block::Paragraph(i) | Block::Quote(i) | Block::Item { body: i, .. } => of(i),
                Block::Table { head, rows } => head.iter().chain(rows.iter().flatten()).flat_map(of).collect(),
                _ => vec![],
            }).collect()
        };
        for (md, want) in [
            ("- 料金: https://a.b/c?d=e&f=g#h", vec!["https://a.b/c?d=e&f=g#h"]),
            ("https://a.bを見る。（https://c.d/e）、http://f.g.", vec!["https://a.b", "https://c.d/e", "http://f.g"]),
            ("(see https://a.b/c_(d)) and **https://e.f**, <https://g.h>", vec!["https://g.h", "https://a.b/c_(d)", "https://e.f"]),
            ("| A |\n|---|\n| https://a.b |", vec!["https://a.b"]),
            ("`https://a.b` and https:// and https", vec![]),
            ("https://a.b/pkg/__init__.py と https://a.b/_foo_/x_y_", vec!["https://a.b/pkg/__init__.py", "https://a.b/_foo_/x_y"]),
            ("__https://a.b__", vec!["https://a.b"]),
            ("https://a.b/*c*/d", vec![]),
            ("```\nhttps://a.b\n```", vec![]),
        ] {
            assert_eq!(urls(md), want, "{md}");
        }
        assert_eq!(text("[x](https://a.b/__c__/d) `https://a.b/__c__`"), ["x https://a.b/__c__/d https://a.b/__c__"]);
        assert_eq!(Screen::new("見る: https://a.b です").at("https://a.b"), (Color::Blue, Modifier::UNDERLINED));
    }

    #[test]
    fn only_web_pages_can_be_opened() {
        for (url, opens) in [("https://a.b", true), ("http://a.b", true), ("file:///Applications/X.app", false),
                             ("x-app://run", false), ("docs/a.md", false), ("javascript:x", false)] {
            let color = linked(Style::new(), url).underline_color;
            assert_eq!(color.and_then(url_of), opens.then(|| url.to_string()), "{url}");
        }
    }

    #[test]
    fn a_wide_table_wraps_its_cells_and_cuts_nothing() {
        // 40 columns: "Key" keeps its width, the long column gets the rest
        assert_eq!(text(&format!("| Key | Text |\n|---|---|\n| a | short |\n| b | {}END |", "word ".repeat(12))), [
            "Key │ Text",
            "────┼───────────────────────────────────",
            "a   │ short",
            "────┼───────────────────────────────────",
            "b   │ word word word word word word word",
            "    │ word word word word word END",
        ]);
    }

    #[test]
    fn a_table_too_tall_to_read_across_becomes_a_list_with_the_columns_names() {
        let (why, what) = ("理由の文です。".repeat(12), "`code` の説明。".repeat(12));
        let shown = text(&format!("| 観点 | 決定 | 理由 |\n|---|---|---|\n| 路線 | {what} | {why} |\n| 基盤 | なし |  |"));
        assert_eq!(shown[0], "観点  路線");
        assert!(shown[1].starts_with("決定  code の説明。") && shown[2].starts_with("      "), "{shown:#?}");
        assert_eq!(shown[shown.len() - 3..], ["─".repeat(40), "観点  基盤".into(), "決定  なし".into()]);
        let all: String = shown.concat().replace(' ', "");
        assert!(all.contains(&why) && !all.contains('…') && shown.iter().all(|l| cols(l) <= 40), "{shown:#?}");
        assert!(Screen::new(&format!("| A | B | C |\n|---|---|---|\n| first | {what} | {why} |")).at("first").1.contains(Modifier::BOLD));
    }

    #[test]
    fn a_table_without_rows_still_shows_its_columns() {
        let head = "| Column-one | Column-two | Column-three | Column-four |\n|---|---|---|---|\n";
        assert_eq!(text(head), ["Column-one", "Column-two", "Column-three", "Column-four"]);
        assert_eq!(text(&format!("{head}| | | | |")), ["Column-one", "Column-two", "Column-three", "Column-four"]);
    }

    #[test]
    fn a_url_of_only_brackets_takes_no_time() {
        let start = std::time::Instant::now();
        assert_eq!(urls(&format!("https://a.b/{}", ")".repeat(200_000))), vec![0..12]);
        assert!(start.elapsed().as_secs() < 2);
    }

    #[test]
    fn a_table_can_be_drawn_at_any_width() {
        let md = format!("| 観点 | B | C |\n|---|---|---|\n| 路線 | {} | `x` |\n\n| 一 |\n|---|\n| {} |", "長い文".repeat(30), "語".repeat(30));
        for width in 0..60 {
            markdown_lines(&md, width, &mut vec![]);
        }
    }

    #[test]
    fn text_right_under_a_list_or_a_table_is_not_part_of_it() {
        assert_eq!(text("- 項目\n次の文 **a**\nその次\n2. two"), ["  • 項目", "次の文 a", "その次", "2. two"]);
        assert_eq!(text("1. a\n**題**\n- b"), ["  1. a", "", "■ 題", "  • b"]);
        assert_eq!(text("intro\n| A | B |\n|---|---|\n| 1 | `x\\|y` |\nafter"), ["intro", "A │ B", "──┼────", "1 │ x|y", "after"]);
    }

    #[test]
    fn a_line_that_is_all_bold_is_a_heading_and_no_other_is() {
        assert_eq!(text("x\n**A `b`**\ny\n**C**:\n**D** e\n**F** **G**"), ["x", "", "■ A b", "y", "", "■ C", "D e", "F G"]);
    }

    /// The text of a paragraph with its bold parts in [] and its italic parts in <>.
    fn emphasis(md: &str) -> String {
        let blocks = parse(md);
        let [(_, Block::Paragraph(p))] = &blocks[..] else { panic!("{md}: {blocks:?}") };
        let mut out = String::new();
        for (at, c) in p.text.char_indices().chain([(p.text.len(), '\0')]) {
            let signs = |edge: fn(&Range<usize>) -> usize, bold: char, italic: char| p.marks.iter()
                .filter(|(r, _)| edge(r) == at)
                .filter_map(|(_, m)| match m { Mark::Bold => Some(bold), Mark::Italic => Some(italic), _ => None })
                .collect::<String>();
            out.push_str(&signs(|r| r.end, ']', '>'));
            out.push_str(&signs(|r| r.start, '[', '<'));
            out.push(c);
        }
        out.trim_end_matches('\0').to_string()
    }

    #[test]
    fn emphasis_next_to_japanese_letters_is_read_without_spaces_around_it() {
        for (md, want) in [
            ("**「引用」**です", "[「引用」]です"),
            ("**(注)**を読む", "[(注)]を読む"),
            ("これは**重要。**次に", "これは[重要。]次に"),
            ("**太字**です", "[太字]です"),
            // the start of it, and more than one in a sentence: the text between two is not bold
            ("これは**「引用」**です", "これは[「引用」]です"),
            ("**「A」**と**「B」**です", "[「A」]と[「B」]です"),
            ("「注」**重要**です。**次**は", "「注」[重要]です。[次]は"),
            ("**完了。**PR は**`task`**と**C++**と**50%**の**[文](https://x.y)**だ", "[完了。]PR は[task]と[C++]と[50%]の[文]だ"),
            // symbols: emoji, arrows, units
            ("**完了✅**です", "[完了✅]です"),
            ("これは**🚀開始**です", "これは[🚀開始]です"),
            ("**A→**です", "[A→]です"),
            ("これは**→ 次へ**です", "これは[→ 次へ]です"),
            ("これは**★重要**です", "これは[★重要]です"),
            ("**気温 5℃**です", "[気温 5℃]です"),
            ("値は**¥100**です", "値は[¥100]です"),
            ("これは**⚠️ 注意**です", "これは[⚠️ 注意]です"),
            ("これは**注意⚠️**です", "これは[注意⚠️]です"),
            ("これは**重要**⚠️です", "これは[重要]⚠️です"),
            ("**前**→**後**です", "[前]→[後]です"),
            // punctuation that English has too
            ("これは**“引用”**です", "これは[“引用”]です"),
            ("**待つ…**次に", "[待つ…]次に"),
            // the other marks
            ("これは*「引用」*です", "これは<「引用」>です"),
            ("これは__「引用」__です", "これは[「引用」]です"),
            ("これは_(注)_です", "これは<(注)>です"),
            ("これは***「引用」***です", "これは<[「引用」]>です"),
        ] {
            let got = emphasis(md);
            // which of two marks over the same text comes first does not matter
            assert_eq!(got.replace("[<", "<[").replace(">]", "]>"), want, "{md}");
        }
        assert_eq!(text("| **「A」**は | b |\n|---|---|\n| **(注)**を | **「c」** |"), ["「A」は │ b", "────────┼──────", "(注)を  │ 「c」"]);
        assert_eq!(Screen::new("- 項目の**「引用」**です").at("「引用」"), (Color::Reset, Modifier::BOLD));
    }

    #[test]
    fn code_globs_operators_and_english_are_read_as_before() {
        for md in ["`**「x」**です`", "``これは**「x」**です``"] {
            let blocks = parse(md);
            let [(_, Block::Paragraph(p))] = &blocks[..] else { panic!() };
            assert_eq!((p.text.as_str(), &p.marks[..]), (md.trim_matches('`'), &[(0..p.text.len(), Mark::Code)][..]));
        }
        assert_eq!(text("`**x**です`"), ["**x**です"]);
        assert_eq!(text("```\n**「x」**です\n```\n\n    **「y」**です"), ["┌─ ", "│ **「x」**です", "└─", "", "┌─ ", "│ **「y」**です", "└─"]);
        assert_eq!(text("[a](https://x.y/「b」**で)"), ["a https://x.y/「b」**で"]);
        for (md, want) in [
            ("a**b**c", "a[b]c"),
            ("**a.**b", "**a.**b"),
            ("a**\"b\"**c", "a**\"b\"**c"),
            ("a*\"foo\"*", "a*\"foo\"*"),
            ("**“Note”**s here", "**“Note”**s here"),
            ("**wait…**then go", "**wait…**then go"),
            ("pre**—x—**post", "pre**—x—**post"),
            ("a*“foo”*", "a*“foo”*"),
            ("**done✅**now", "**done✅**now"),
            ("foo_bar_baz", "foo_bar_baz"),
            ("foo-_(bar)_", "foo-<(bar)>"),
            ("*(**foo**)*", "<([foo])>"),
            ("** a **", "** a **"),
            ("2 ** 3 **", "2 ** 3 **"),
            ("値は 2 ** 3 ** です", "値は 2 ** 3 ** です"),
            (r"\*\*「a」\*\*です", "**「a」**です"),
            ("これは*.mdと*.txtです", "これは*.mdと*.txtです"),
            ("これは**/*.mdとsrc/**です", "これは**/*.mdとsrc/**です"),
            ("__init__を", "__init__を"),
        ] {
            assert_eq!(emphasis(md), want, "{md}");
        }
    }

    #[test]
    fn hints_do_not_move_the_blocks() {
        let md = "**「a」**は**「b」**だ\n\n次\n- c\n";
        let starts: Vec<&str> = parse(md).iter().map(|(at, _)| md[*at..].lines().next().unwrap()).collect();
        assert_eq!(starts, ["**「a」**は**「b」**だ", "次", "- c"]);
    }

    /// A hint next to a mark that pulldown-cmark takes as a letter would stop emphasis that works without it.
    #[test]
    fn hints_are_only_next_to_what_pulldown_cmark_takes_as_punctuation() {
        assert!(punctuation(HINT) && !punctuation(LETTER) && HINT.len_utf8() == LETTER.len_utf8());
        for c in ('\0'..=char::MAX).filter(|c| japanese_punctuation(*c)).chain([OPENING, CLOSING].concat().chars()) {
            assert!(punctuation(c), "{c} U+{:04X}", c as u32);
        }
        for c in ['a', '字', ' ', '\u{FE0F}', '\u{200D}'] {
            assert!(!punctuation(c), "U+{:04X}", c as u32);
        }
    }
}
